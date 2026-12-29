"""Official GIS & EO bulletins. Fetch only configured indexes, never user-supplied URLs."""
import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from . import frontier_sources as extra, frontier_events as events
from .frontier_http import PublicHTTP

SITES = {
    **extra.SITES, **events.SITES,
    "jstars": ("IEEE GRSS · JSTARS 专刊", "https://www.grss-ieee.org/publications/call-for-papers/jstars-special-issues/"),
    "gis": ("地球信息科学学报", "https://www.dqxxkx.cn/CN/column/column49.shtml"),
    "igarss": ("IGARSS 2027 · 重要日期", "https://2027.ieeeigarss.org/important_dates.php"),
    "policy": ("IGARSS 2027 · 投稿规则", "https://2027.ieeeigarss.org/call_for_papers.php"),
    "csgpc": ("中国测绘学会", "https://www.csgpc.org/"),
    "cagis2": ("中国地理信息产业协会 · 通知公告", "https://www.cagis.org.cn/category/cat-27"),
    "cagis": ("中国地理信息产业协会", "https://www.cagis.org.cn/category/cat-97"),
    "isprs": ("ISPRS · 2027 会议日历", "https://sc.isprs.org/calendar/calendar2027/"),
    "ogcnews": ("OGC · 官方动态", "https://www.ogc.org/news/"),
}
STAGES = {
    "Abstract/Manuscript Submission Deadline": "摘要与论文投稿",
    "Student Paper Competition Deadline": "学生论文竞赛",
    "Travel Support Application Deadline": "差旅资助申请",
    "Early Bird Registration Closes": "早鸟注册",
    "Tutorial Registration Deadline": "教程注册",
    "Accepted Paper Registration Deadline": "录用论文注册",
    "Tutorial Proposal Deadline": "教程提案",
    "Community Contributed Theme Proposal Deadline": "社区主题提案",
}
MAIN = next(iter(STAGES))
ZONE = timezone(timedelta(hours=8))


def now():
    return datetime.now(ZONE).isoformat(timespec="seconds")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]


def interval(key):
    if key == "ccfddl":
        return 60
    if key in ("rstsm", "rsde", "iocgm", "gsaw"):
        return 60
    if key in extra.FEEDS:
        return 5
    return 30 if key in extra.JOURNALS or key in extra.SEARCH else 10


def text(node):
    return " ".join(node.stripped_strings)


def date(value):
    for fmt in ("%d %b %Y", "%d %B %Y", "%d %B %y", "%B %d, %Y", "%Y-%m-%d", "%d %Y.%m"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError("日期待核对")



def record_publication(row, value, url):
    """Earliest documented date, preferring exact times within the same day."""
    if not value:
        return
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return
    stamp = (parsed.astimezone(ZONE).isoformat(timespec="seconds") if parsed.tzinfo
             else parsed.date().isoformat())
    if stamp > now():
        return
    old = row.get("publishedAt", "")
    def order(v):
        return v[:10], v[11:] or "99"
    if not old or order(stamp) < order(old):
        row.update(publishedAt=stamp, publicationUrl=url)


def publication_metadata(row, soup):
    for tag in soup.select('meta[property="article:published_time"],meta[itemprop="datePublished"],'
                           'meta[name="citation_publication_date"],time[itemprop="datePublished"]'):
        record_publication(row, tag.get("content") or tag.get("datetime"), row["links"][0])
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            obj = json.loads(script.string or "")
        except ValueError:
            continue
        nodes = obj if isinstance(obj, list) else obj.get("@graph", [obj]) if isinstance(obj, dict) else []
        for node in nodes if isinstance(nodes, list) else []:
            if isinstance(node, dict) and node.get("@type") in ("Article", "NewsArticle", "BlogPosting"):
                record_publication(row, str(node.get("datePublished", "")), row["links"][0])


def publication_index(rows, data):
    # The GRSS feed lists individual calls, while the journal page lists their deadlines.
    def topic(value):
        return re.sub(r"[\W_]+", "", value.casefold().removeprefix("special issue on").removeprefix("jstars 专刊｜"))
    calls = {topic(r["title"]): r for r in data.get("grssnews", {}).get("rows", [])
             if "/jstars-special-issues/" in r["links"][0]}
    for row in rows:
        announcement = calls.get(topic(row["title"]))
        if announcement:
            record_publication(row, announcement.get("publishedAt") or announcement["date"], announcement["links"][0])


def parse(key, raw):
    name, url = SITES[key]
    rows = {}

    def add(identity, kind, title, lead, note, when, label, href="", secondary="", **meta):
        links = [urljoin(url, href)]
        if secondary:
            links.append(urljoin(url, secondary))
        host = "github.com" if key in extra.REPOS else urlsplit(url).netloc
        if any(urlsplit(link).netloc != host or urlsplit(link).scheme != "https"
               or re.search(r'[\s\\<>]', link) for link in links):
            return
        if when:
            datetime.strptime(when, "%Y-%m-%d")
        uid = digest([key, identity])
        item = dict(id=uid, site=key, kind=kind, title=title, lead=lead, note=note,
                    date=when, label=label, links=links, **meta)
        if kind != "院士与基金" and (kind == "奖项动态" or events.AWARDS.search(title)):
            item.update(kind="奖项动态", stage=events.award_stage(title))
            if item["stage"] == "公示或初评":
                item["note"] = "当前为公示或初评阶段，最终名单请以正式公告为准。"
        precise = item.pop("publishedAt", "")
        if (precise or label == "发布") and key not in ("baidulog", "amap2", "tencent"):
            record_publication(item, precise or when, links[0])
        if uid in rows and rows[uid] != item:
            raise ValueError("同一事项存在多个版本")
        rows[uid] = item

    if key in events.SITES:
        events.read(key, raw, add)
        if not rows:
            raise ValueError("页面结构待核对")
        return list(rows.values())
    if key in extra.SITES:
        extra.read(key, raw, add)
        if not rows and (key in extra.JOURNALS or key in ("cpgis", "gsc2", "baidulog", "amap2", "ganos", "yg")):
            raise ValueError("页面结构待核对")
        return list(rows.values())
    soup = BeautifulSoup(raw, "html.parser")
    for el in soup.select("del,s,strike,script,style"):
        el.decompose()
    if key == "jstars":
        for h in soup.select("h4"):
            if not text(h).startswith("Special Issue on"):
                continue
            topic = text(h).removeprefix("Special Issue on").strip(' “”"')
            box = h.parent.parent.parent
            detail = text(box)
            dates = re.findall(r"Submission Date (?:Start|End):\s*(\d+ \w+ \d{4})", detail)
            if len(dates) != 2:
                raise ValueError("专刊日期待核对")
            start, end = map(date, dates)
            if end < start:
                raise ValueError("专刊日期倒置")
            editors = re.search(r"Guest Editors?:\s*(.*?)\s*Call for Papers", detail)
            pdf = box.select_one('a[href$=".pdf" i]')
            add(topic, "专刊征稿", "JSTARS 专刊｜" + topic,
                f"IEEE JSTARS 专刊「{topic}」的投稿窗口为 {start} 至 {end}。",
                (f"客座编辑为 {editors[1]}。\n\n" if editors else "") +
                "投稿前请对照征稿启事核对选题范围、稿件类型和投稿入口。具体截止时刻与时区以投稿系统为准。",
                end, "截稿", secondary=pdf["href"] if pdf else "")
    elif key == "gis":
        for a in soup.select('a[href*="item"]'):
            title = text(a)
            m = re.search(r"\((\d{4}-\d\d-\d\d)\)$", text(a.parent))
            if "征稿" in title and m:
                stamp = date(m[1])
                add(a["href"], "专刊征稿", "地球信息科学学报｜" + title,
                    f"《地球信息科学学报》于 {stamp} 列出「{title}」。",
                    "请在专题页面核对征稿范围、投稿截止时间及投稿栏目。列表日期仅代表公告时间。",
                    stamp, "发布", a["href"])
    elif key == "igarss":
        for tr in soup.select("tr"):
            line = text(tr)
            for stage, cn in STAGES.items():
                if line.startswith(stage):
                    end = date(line[len(stage):].strip())
                    add(stage, "会议截止", f"IGARSS 2027｜{cn}截止提醒",
                        f"IGARSS 2027 公布的{cn}截止日期为 {end}。",
                        f"重要日期表对应条目为「{stage}」。请按所参加的环节安排材料提交，具体关站时刻与时区请在会议系统核对。",
                        end, "截止", main=stage == MAIN)
        if not any(i["main"] for i in rows.values()):
            raise ValueError("未找到主会投稿日期")
    elif key == "policy":
        parts = [text(p) for p in soup.select("p,li")]
        line = next(x for x in parts if x.startswith("The final submission deadline is "))
        end = date(line.split(" is ")[-1].strip(". "))
        rules = [x for x in parts if x.startswith(("Full Papers (", "Abstracts (", "Recently Published Articles"))]
        if len(rules) < 2:
            raise ValueError("投稿类型待核对")
        translated = {
            "Full Papers (4 pages) - Required for inclusion in IEEE Xplore and eligible for the Student Paper Competition.":
                "全文投稿须准备 4 页。希望论文被 IEEE Xplore 收录，或参加学生论文竞赛，应选择全文投稿。",
            "Abstracts (400-600 words) - Not published in IEEE Xplore but considered for oral or poster sessions.":
                "摘要投稿要求 400 至 600 词。摘要可参与口头或海报报告遴选，不收入 IEEE Xplore。",
            "Recently Published Articles - Papers published in a Q1-ranked journal after January 1, 2026. All accepted submissions will be organized into oral or interactive poster sessions.":
                "已发表论文通道面向 2026 年 1 月 1 日之后在 Q1 期刊发表的论文。"
        }
        rules = [translated.get(rule, rule) for rule in rules]
        add("rules", "政策与标准", "IGARSS 2027｜投稿类型与收录要求",
            "准备投 IGARSS 2027？请先核对征稿页列出的稿件类型和收录条件。",
            "\n\n".join(rules) + f"\n\n征稿页列出的投稿截止日期为 {end}。", end, "截止", main=True)
    elif key in ("csgpc", "cagis", "cagis2"):
        for a in soup.select("a.notice-item-content-title[href]" if key == "csgpc" else "a[href]"):
            href = a["href"]
            title = text(a)
            if key == "csgpc":
                m = re.match(r"\d+ \d{4}\.\d+", text(a.parent.parent))
                if not m or "会费" in title or not re.fullmatch(r"/detail/\d+\.html", href):
                    continue
                published = date(m[0])
            else:
                if not re.fullmatch(r"/\d+\.html", href) or not re.search(r" \d{4}-\d\d-\d\d$", title):
                    continue
                title, stamp = title.rsplit(" ", 1)
                published = date(stamp)
            kind, note = "领域动态", "具体适用对象、办理要求及附件请查阅原公告。"
            if re.search("标准|征求意见|规范|政策|管理办法", title):
                kind = "政策与标准"
                if "征求意见" in title:
                    note = "本次处于征求意见阶段。请查阅附件中的草案、反馈渠道和反馈期限，暂不能作为正式实施依据。"
            elif re.search("召开|学术|研讨会|年会|培训|研修班|论坛", title):
                kind, note = "学术会议", "这里列出的是通知发布日期。参会前请查看原文中的日程、地点和报名要求，并留意后续通知。"
            add(href, kind, title, f"{name}官网在 {published} 列出「{title}」。", note, published, "发布", href)
    elif key == "isprs":
        for tr in soup.select("tr"):
            cols = [text(td) for td in tr.select("td")]
            if len(cols) != 4:
                continue
            m = re.fullmatch(r"(\d+)(?:[-–]\d+)? (\w+) (2027)", cols[0])
            if m:
                title = cols[1].removesuffix("website").strip()
                add(title, "学术会议", title, f"ISPRS 会议日历收录了 {title}。",
                    f"日程为 {cols[0]}，地点为 {cols[2]}。报名及征稿信息请从日历中的活动官网进一步核对。",
                    date(" ".join(m.groups())), "开幕")
    elif key == "ogcnews":
        for a in soup.select('a[href*="/announcement/"]'):
            if len(text(a)) < 25:
                continue
            m = re.search(r"\w+ \d+, \d{4}", text(a.parent.parent.parent.parent))
            if m:
                stamp = date(m[0])
                add(a["href"], "领域动态", text(a), f"开放地理空间联盟（OGC）于 {stamp} 发布公告「{text(a)}」。",
                    "可从文末链接查看公告全文及相关技术资料。", stamp, "发布", a["href"])
    if not rows:
        raise ValueError("页面结构待核对")
    return list(rows.values())


def detail(row, raw):
    """Only lift explicitly labelled dates, never dates from sidebars or signatures."""
    soup = BeautifulSoup(raw, "html.parser")
    heading = text(soup) if row["site"] == "gsc2" else text(soup.title) if soup.title else ""
    if "".join(row["title"].split()) not in "".join(heading.split()):
        raise ValueError("标题不符")
    publication_metadata(row, soup)
    body = "".join("".join(text(p).split()) for p in soup.select("p"))
    meeting = re.search(r"定于(\d{4})年(\d{1,2})月(\d{1,2})(?:[-—至]\d{1,2})?日在([^，。]{2,20})召开", body)
    feedback = re.search(r"于(\d{4})年(\d{1,2})月(\d{1,2})日前反馈", body)
    match = meeting if row["kind"] == "学术会议" else feedback
    if match:
        stamp = datetime(*map(int, match.groups()[:3])).date().isoformat()
        if stamp < row["date"]:
            raise ValueError("时间需核对")
        row["date"] = stamp
        if match is meeting:
            row.update(label="开幕", note="通知显示，会议" + meeting[0] + "。参会前请查看最新日程和报名要求。")
        else:
            row.update(label="反馈须早于", note=f"请在 {stamp} 前反馈意见。\n\n" + row["note"])
    row["detail"] = True
    return extra.cutoff_rows("\n".join(text(x) for x in soup.select("p,tr")))


def check(key, loader, download=None):
    try:
        raw = loader(key) if loader else download(SITES[key][1])
        rows = parse(key, raw)
        partial = False
        if key in ("cpgis", "igugis", "policy"):
            soup = BeautifulSoup(raw, "html.parser")
            for row in rows:
                publication_metadata(row, soup)
        if key == "cpgis" and not loader:
            homepage = "https://www.cpgis.org/"
            try:
                soup = BeautifulSoup(download(homepage), "html.parser")
                for a in soup.select('a[href]'):
                    if urljoin(homepage, a["href"]) == SITES[key][1] and "Geoinformatics 2027" in text(a):
                        match = re.match(r"^(20\d\d-\d\d-\d\d)\b", text(a.parent.parent).removeprefix(text(a)).strip())
                        if match:
                            for row in rows:
                                record_publication(row, match[1], homepage)
            except (ValueError, requests.RequestException):
                pass
        if not loader and key in ("IJGI", "RS"):
            # Limit pagination and construct URLs only from our known publisher hosts.
            indexed = {r["id"]: r for r in rows}
            for page in (2, 3):
                path = urlsplit(SITES[key][1]).path + "?page=" + str(page)
                if not BeautifulSoup(raw, "html.parser").find("a", href=path):
                    break
                try:
                    raw = download(SITES[key][1] + "?page=" + str(page))
                    for entry in parse(key, raw):
                        indexed.setdefault(entry["id"], entry)
                except (ValueError, requests.RequestException):
                    partial = True
                    break
            rows = list(indexed.values())
        if not loader and key in ("cagis", "cagis2", "csgpc", "gsc2", "csnotice"):
            for row in rows[:6]:
                if row["kind"] not in ("政策与标准", "学术会议") or row["date"] < (
                        datetime.now(ZONE) - timedelta(days=30)).date().isoformat():
                    continue
                # Parser has already restricted the host and numeric detail path.
                try:
                    deadlines = detail(row, download(row["links"][0]))
                    for stage, stamps in deadlines.items():
                        title = row["title"] + "｜" + stage + "截止"
                        conflict = len(stamps) > 1
                        rows.append(dict(row, id=digest([key, row["id"], stage]), kind="会议截止",
                                         title=title, date="" if conflict else min(stamps),
                                         label="日期冲突" if conflict else "截止",
                                         lead=f"{stage}截止日期：" + "、".join(sorted(stamps)) + "。",
                                         note="请核对原通知中的提交入口、时区及后续延期信息。",
                                         review="多个日期待核对" if conflict else ""))
                except (ValueError, requests.RequestException):
                    row["detailError"] = True
        return dict(rows=rows, checked=now(), error="", partial=partial)
    except Exception as e:
        error = str(e) if isinstance(e, ValueError) and str(e).startswith(("HTTP ", "专刊", "日期", "同一", "同站")) else (
            "连接失败" if isinstance(e, requests.RequestException) else "页面结构或日期待核对")
        return dict(error=error)


class Frontier:
    def __init__(self, home):
        self.path = home / "frontier.json"
        self.data = json.loads(self.path.read_text("utf8")) if self.path.exists() else {}
        for key, source in self.data.items():
            if "publications" not in source:
                source.pop("next", None)
                for row in source.get("rows", []):
                    if row["label"] == "发布" and key not in ("baidulog", "amap2", "tencent"):
                        record_publication(row, row["date"], row["links"][0])
        self.http = PublicHTTP(home / "frontier-http")
        self.lock = threading.Lock()
        self.last = -600

    def start(self, automatic=False):
        if all(self.data.get(k, {}).get("next", "") > now() for k in SITES):
            return False
        if not self.lock.acquire(False):
            return False
        if not automatic and time.monotonic() - self.last < 300:
            self.lock.release()
            return False
        if not automatic:
            self.last = time.monotonic()

        def run():
            try:
                self.refresh(automatic=automatic)
            except Exception:
                import logging
                logging.exception("Frontier refresh failed")
            finally:
                self.lock.release()
        threading.Thread(target=run, daemon=True).start()
        return True

    def schedule(self):
        def loop():
            while True:
                self.start(automatic=True)
                time.sleep(30)
        threading.Thread(target=loop, daemon=True).start()

    def refresh(self, loader=None, automatic=False):
        stamp = now()
        due = [k for k in SITES if (loader and not automatic) or self.data.get(k, {}).get("next", "") <= stamp]
        if not due:
            return
        # Avoid hammering restricted publisher hosts. A single worker per host.
        groups = {}
        for key in due:
            groups.setdefault(urlsplit(SITES[key][1]).netloc, []).append(key)

        def batch(keys):
            keys.sort(key=lambda k: (bool(self.data.get(k, {}).get("error")), interval(k)))
            return {k: check(k, loader, self.http.get) for k in keys}

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = {k: v for group in pool.map(batch, groups.values()) for k, v in group.items()}
        data = dict(self.data)
        for k, result in results.items():
            old = self.data.get(k, {})
            if result["error"]:
                result = {**old, **result}
            else:
                previous = {r["id"]: r for r in old.get("rows", [])}
                for row in result["rows"]:
                    before = previous.get(row["id"], {})
                    if row.get("detailError") and before.get("detail"):
                        row.update(before, detailError=True)
                        continue
                    row["version"] = digest({k: v for k, v in row.items()
                                             if k not in ("publishedAt", "publicationUrl")})
                    row["seen"] = before.get("seen", result["checked"])
                    if before and not before.get("detailError") and before["version"] != row["version"]:
                        row["changedAt"] = result["checked"]
                        row["change"] = "日期变动，原为 " + before["date"] if before["date"] != row["date"] else "公告内容有更新"
                    elif before.get("change"):
                        row["change"] = before["change"]
                        row["changedAt"] = before.get("changedAt", row["seen"])
            failures = old.get("failures", 0) + 1 if result["error"] else 0
            delay = min(360, interval(k) * 2 ** min(failures, 5))
            retry = datetime.now(ZONE) + timedelta(minutes=delay)
            if not loader:
                paused = self.http.cooldown(SITES[k][1])
                if paused > retry.timestamp():
                    retry = datetime.fromtimestamp(paused, ZONE)
            data[k] = dict(result, attempted=stamp, failures=failures, next=retry.isoformat(timespec="seconds"))
        for key in set(results) | ({"jstars"} if "grssnews" in results and "jstars" in data else set()):
            source = data[key] = dict(data[key])
            rows = source["rows"] = [dict(row) for row in source.get("rows", [])]
            if key == "jstars":
                publication_index(rows, data)
            old = self.data.get(key, {})
            history = dict(old.get("publications", {}))
            for row in [*old.get("rows", []), *rows]:
                if row.get("publishedAt"):
                    history.setdefault(row["id"], [row["publishedAt"], row["publicationUrl"]])
            for row in rows:
                if row["id"] in history:
                    record_publication(row, *history[row["id"]])
                    history.pop(row["id"])
                    history[row["id"]] = [row["publishedAt"], row["publicationUrl"]]
            source["publications"] = dict(list(history.items())[-2000:])
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        tmp.replace(self.path)
        self.data = data

    def listing(self):
        data = self.data
        sources, items = {}, []
        today = now()[:10]
        included = set()
        matched = {row.get("publicationUrl") for row in data.get("jstars", {}).get("rows", [])}
        for k, (name, url) in SITES.items():
            result = data.get(k, {})
            status = result.get("error", "等待采集")
            checked = result.get("checked", "")
            if checked and not status and datetime.fromisoformat(now()) - datetime.fromisoformat(checked) > timedelta(minutes=interval(k) * 3):
                status = "待更新"
            group = ("检索线索" if k in extra.SEARCH else "期刊" if k in extra.JOURNALS or k in ("gis","jstars","yg","grssnews") else
                     "厂商" if k in extra.REPOS or k in ("baidulog","google3","amap2","ganos") else
                     "评价与人才" if k in ("cas3","cae2","igs","air","air2","nsfc3","las","clarpress") else "会议与行业")
            if k == "ccfddl":
                url = "https://ccfddl.github.io/"
            sources[k] = dict(name=name, url=url, checked=checked, error=status, group=group,
                              partial=result.get("partial", False),
                              count=len(result.get("rows", [])), minutes=interval(k),
                              attempted=result.get("attempted", ""), retry=result.get("next", ""))
            for row in result.get("rows", []):
                if k == "grssnews" and row["links"][0] in matched:
                    continue
                old = bool(row["date"]) and (row["date"] < today if row["label"] not in ("发布", "索引") else
                       (datetime.fromisoformat(today) - datetime.fromisoformat(row["date"])).days > 30)
                blocked = "缓存待复核" if status else "详情待核对" if row.get("detailError") else row.get("review", "")
                if row["label"] == "发布" and row["date"] > today:
                    blocked = "发布日期待核对"
                item = dict(row, old=old, blocked=blocked, checked=checked)
                if k in ("baidulog", "amap2", "tencent"):
                    item["label"] = "提交" if k == "tencent" else "日志"
                if item["kind"] in ("领域动态", "政策与标准", "学术会议") and events.AWARDS.search(item["title"]):
                    item.update(kind="奖项动态", stage=events.award_stage(item["title"]))
                if item.get("dueAt"):
                    item["old"] = item["dueAt"] < now()
                if item["kind"] == "奖项动态" and len(item["links"]) == 1 and item["links"][0] != url:
                    if item["links"][0] in included:
                        continue
                    included.add(item["links"][0])
                if k == "ccfddl":
                    item["links"] = [row["official"], url]
                items.append(item)
        main = [i for i in items if i.get("main")]
        for i in main:
            if len(main) != 2 or any(sources[x["site"]]["error"] for x in main):
                i["blocked"] = "待双页核对"
            elif main[0]["date"] != main[1]["date"]:
                i["blocked"] = "官网日期冲突"
            else:
                i["links"] = [*i["links"], SITES["policy" if i["site"] == "igarss" else "igarss"][1]]
                i["verified"] = True
        for item in items:
            if item["blocked"] or item["old"]:
                continue
            refs = [f"[{n}] {sources[item['site']]['name'] if n == 1 else ('征稿文件' if item['site'] in ('jstars', 'GRSM') else '会议官网对照页')}\n\n{url}"
                    for n, url in enumerate(item["links"], 1)]
            if item.get("publicationUrl") and item["publicationUrl"] not in item["links"]:
                refs.append(f"[{len(refs)+1}] 首发时间依据\n\n{item['publicationUrl']}")
            item["article"] = dict(title=item["title"] if len(item["title"]) <= 64 else item["title"][:63] + "…", summary=item["lead"][:120],
                                   body=item["lead"] + "\n\n" + item["note"], sourceUrl=item["links"][0],
                                   references="**信息来源**\n\n" + "\n\n".join(refs) +
                                   "\n\n查阅日期：" + item["checked"][:10])
        return dict(sources=sources, items=items, running=self.lock.locked(), today=today)
