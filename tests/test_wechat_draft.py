"""Offline checks. No credentials, network access or real draft writes."""
import base64
import json
import os
import unittest
from unittest.mock import Mock, patch

import requests

from scholar import wechat_draft as wechat

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                       "+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def reply(**payload):
    response = Mock(status_code=200)
    response.json.return_value = payload
    return response


class WechatDraftTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, WECHAT_APP_ID="example", WECHAT_APP_SECRET="secret",
                                     WECHAT_THUMB_MEDIA_ID="default-cover"))
        self.post = self.enterContext(patch.object(wechat.requests, "post"))
        self.load = Mock(return_value=PNG)
        self.draft = {"title": "空间分析", "summary": "研究摘要", "author": "编辑",
                      "sourceUrl": "https://doi.org/10.123/abc"}

    def test_uploads_deduplicated_images_then_adds_one_draft(self):
        self.post.side_effect = [
            reply(access_token="token"), reply(url="https://mmbiz.qpic.cn/illustration"),
            reply(media_id="new-cover"), reply(media_id="my-draft"),
        ]
        html = '<section><img src="figures/fig1.png"><p>内容</p><img src="figures/fig1.png"></section>'
        result = wechat.submit(dict(self.draft, cover="cover.png"), html, self.load)
        self.assertEqual(result, "my-draft")
        self.assertEqual([c.args[0] for c in self.load.call_args_list], ["figures/fig1.png", "cover.png"])
        calls = self.post.call_args_list
        self.assertEqual([c.args[0] for c in calls], [wechat.API + path for path in (
            "stable_token", "media/uploadimg", "material/add_material", "draft/add")])
        self.assertTrue(all(not c.kwargs["allow_redirects"] for c in calls))
        self.assertIs(calls[0].kwargs["json"]["force_refresh"], False)
        self.assertEqual(calls[1].kwargs["files"]["media"][1], PNG)
        self.assertEqual(calls[2].kwargs["params"], {"access_token": "token", "type": "image"})
        body = calls[3].kwargs["data"]
        self.assertIn("空间分析".encode(), body)
        article, = json.loads(body)["articles"]
        self.assertEqual(article["content"].count("https://mmbiz.qpic.cn/illustration"), 2)
        self.assertNotIn("figures/", article["content"])
        self.assertEqual(article["thumb_media_id"], "new-cover")
        self.assertEqual(article["content_source_url"], self.draft["sourceUrl"])
        self.assertEqual(article["digest"], self.draft["summary"])
        self.assertEqual(article["author"], self.draft["author"])

    def test_default_cover_and_sanitized_html(self):
        self.post.side_effect = [reply(access_token="token"), reply(media_id="draft")]
        html = ('<p onclick="bad()" style="font-size:16px;color:#123456;background:url(//example.org)">'
                '<a href="javascript:bad()">外链</a><a href="https://doi.org/x">论文</a></p>')
        wechat.submit(self.draft, html, self.load)
        self.load.assert_not_called()
        article = json.loads(self.post.call_args.kwargs["data"])["articles"][0]
        self.assertEqual(article["thumb_media_id"], "default-cover")
        self.assertEqual(article["content"], '<p style="font-size:16px;color:#123456">'
                         '<a>外链</a><a href="https://doi.org/x">论文</a></p>')

    def test_bad_input_makes_no_calls(self):
        for changes, html in [
            ({"cover": "../cover.png"}, "稿件"), ({"sourceUrl": "file:///etc/abc"}, "稿件"),
            ({"title": " "}, "稿件"), ({"summary": "字" * 121}, "稿件"), ({}, "<p></p>"),
            ({}, "<script>bad()</script>"), ({}, "字" * 20_000),
            ({}, '<img src="https://host/image.png">'), ({}, '<img src="/local.png">'),
            ({}, '<img src="figures/../private.png">'), ({}, '<img src="figures/movie.gif">'),
        ]:
            with self.subTest(changes=changes, html=html[:40]), self.assertRaises(ValueError):
                wechat.submit(dict(self.draft, **changes), html, self.load)
        self.load.assert_not_called()
        self.post.assert_not_called()

    def test_missing_account_cover_and_file(self):
        os.environ["WECHAT_THUMB_MEDIA_ID"] = ""
        self.assertTrue(wechat.configured())
        with self.assertRaisesRegex(ValueError, "封面"):
            wechat.submit(self.draft, "正文", self.load)
        self.load.side_effect = FileNotFoundError("private/path")
        with self.assertRaisesRegex(ValueError, "cover.png") as error:
            wechat.submit(dict(self.draft, cover="cover.png"), "正文", self.load)
        self.assertNotIn("private", str(error.exception))
        os.environ["WECHAT_APP_SECRET"] = " "
        self.assertFalse(wechat.configured())
        with self.assertRaisesRegex(ValueError, "WECHAT_APP_SECRET"):
            wechat.submit(self.draft, "正文", self.load)
        self.post.assert_not_called()

    def test_handles_uncertain_draft_response_without_retries_or_token_leaks(self):
        self.post.side_effect = [reply(access_token="token"), requests.Timeout("access_token=token")]
        with self.assertRaisesRegex(ValueError, "核对") as error:
            wechat.submit(self.draft, "正文", self.load)
        self.assertNotIn("token", str(error.exception))
        self.assertEqual(self.post.call_count, 2)

    def test_rejects_wechat_errors_without_echoing_raw_details(self):
        self.post.return_value = reply(errcode=40164, errmsg="secret")
        with self.assertRaisesRegex(ValueError, "40164.*白名单") as error:
            wechat.submit(self.draft, "正文", self.load)
        self.assertNotIn("secret", str(error.exception))
        self.post.assert_called_once()

    def test_resizes_large_inline_copy(self):
        self.load.return_value = PNG + bytes(1_000_000)
        _, image, mime = wechat._image("fig1.png", self.load, inline=True)
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(image.startswith(b"\xff\xd8\xff"))
        self.assertLess(len(image), 1_000_000)
        self.assertTrue(self.load.return_value.startswith(PNG))
