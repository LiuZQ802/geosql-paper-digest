import {test} from 'node:test';
import assert from 'node:assert/strict';
import {crc32} from 'node:zlib';
import {template, response, portable, withFigure, figureCaption} from '../studio/pages-layout.js';

const paper = {
  date: '2026-05-07', title_zh: '空间分析', title: 'Study', authors: ['A. Author'],
  url: 'https://example.org/article', code_url: 'https://example.org/code',
  digest: {
    tldr: '导读短句', problem: '研究问题描述', method: ['步骤一', '步骤二'],
    evidence: ['证据一', '证据二'], value: '实证价值', limitations: ['条件限制'],
    inspiration: ['私人研究计划'], verdict_reason: '评分理由'
  }
};
const skim = {title: 'Another study', abstract_zh: '🌏'.repeat(128)};
const path = 'figures/原图-1.png';
const draft = {
  title: '稿件标题 <&>', summary: '这是分享摘要', notes: '内部编辑备注', color: '#2E5339',
  body: '## 1 方法\n\n**研究结果**与*补充*\n\n[论文](https://example.org/?a=1&b=2)\n\n'
    + `![图1 "标签" & 图注](${path})\n\n**图1**说明\n\n![重复引用](${path})`,
  assets: [path, 'cover.jpg', 'figures/unused.png'], cover: 'cover.jpg'
};
const imageURL = name => 'blob:fixture/' + name;

test('templates use public fields, ordered selection and a 120-character summary', () => {
  assert.deepEqual(template('blank', []), {});
  assert.throws(() => template('brief', [paper, skim]), /单篇/);
  assert.throws(() => template('unknown', [paper]), /模板/);
  assert.throws(() => template('roundup', []), /选择/);
  const feature = template('feature', [paper]);
  assert.match(feature.body, /步骤一\n\n步骤二/);
  assert.match(feature.body, /证据二/);
  assert.equal(feature.sourceUrl, paper.url);
  assert.match(response(feature).warnings.join(''), /空章节/);
  const brief = template('brief', [paper]);
  assert.deepEqual(response(brief).warnings, []);
  assert.match(brief.body, /证据一/);
  assert.doesNotMatch(brief.body, /证据二/);
  const short = template('brief', [skim]);
  assert.equal(short.summary, '🌏'.repeat(119) + '…');
  assert.ok(short.body.includes(skim.abstract_zh));
  const roundup = template('roundup', [skim, paper]);
  assert.match(roundup.body, /^## 1 Another study[^]*## 2 空间分析/);
  for (const item of [feature, brief, roundup]) {
    assert.ok(item.body.includes(paper.url) && item.body.includes(paper.code_url));
    assert.doesNotMatch(item.body, /私人研究计划|评分理由|请逐篇核对|未重新核对/);
  }
});

test('source numbering is independent of the draft and the first figure follows the links', () => {
  const caption = figureCaption({note: 'Fig. 8: **分组**\n对比', caption: 'Other'}, '图示');
  assert.equal(caption, '分组 对比');
  assert.equal(figureCaption({caption: '图 4：测量结果'}, '图示'), '测量结果');
  assert.equal(figureCaption({}, '论文首页'), '论文首页');
  for (const kind of ['brief', 'feature']) {
    const {body} = template(kind, [paper]);
    const illustrated = withFigure(body, path, caption);
    assert.ok(illustrated.includes(paper.url + `\n\n![图1](${path})\n\n**图1** 分组 对比\n\n`));
    assert.ok(illustrated.indexOf(path) < illustrated.indexOf(kind === 'brief' ? '**研究发现**' : '## 1'));
  }
  assert.equal(withFigure('正文', path, '图注'), `正文\n\n![图1](${path})\n\n**图1** 图注`);
});

test('preview embeds approved blob URLs, copy uses figure markers, metadata stays separate', () => {
  const loaded = [];
  const result = response(draft, name => {loaded.push(name); return imageURL(name);});
  assert.equal(result.draft, draft);
  assert.deepEqual(loaded, [path]);
  assert.deepEqual(result.warnings, []);
  assert.ok(result.html.includes('src="' + imageURL(path) + '"'));
  assert.match(result.html, /alt="图1 &quot;标签&quot; &amp; 图注"/);
  assert.match(result.html, /<h2 .*<span .*1<\/span>方法/);
  assert.match(result.html, /<strong style="color:#2E5339;[^"]+">研究结果<\/strong>与<em>补充<\/em>/);
  assert.match(result.html, /href="https:\/\/example.org\/\?a=1&amp;b=2"/);
  assert.doesNotMatch(result.html, /【配图/);
  assert.doesNotMatch(result.copy, /<img|blob:/);
  assert.equal(result.copy.split(`【配图 ${path}】`).length, 3);
  assert.doesNotMatch(result.html + result.copy, /稿件标题|这是分享摘要|内部编辑备注/);
});

test('disallowed images, themes and raw HTML cannot trigger remote loads or script execution', async () => {
  const body = '<script>alert(1)</script>\n\n<img src=x onerror=alert(2)>\n\n[恶意](javascript:alert(3))';
  const unsafe = response({...draft, body});
  assert.doesNotMatch(unsafe.html, /<script|<img|href="javascript:/);
  assert.match(unsafe.html, /&lt;script&gt;/);
  assert.throws(() => response({...draft, color: '" onload="alert(1)'}), /主题色/);
  for (const name of ['../secret.jpg', 'figures/../a.png', 'x.svg', 'https://example.org/i.png',
    'figures\\..\\a.png', '//host/a.jpg', 'figures/%2e%2e/a.jpg', 'missing.png']) {
    const unsafeDraft = {...draft, body: `![图片](${name})`, assets: name === 'missing.png' ? [] : [name], cover: ''};
    const result = response(unsafeDraft, assert.fail);
    assert.match(result.warnings.join(''), /配图未导入/);
    assert.doesNotMatch(result.html, /<img/);
    await assert.rejects(portable(unsafeDraft, assert.fail), /补齐素材/);
  }
  assert.doesNotMatch(response(draft, () => 'https://example.org/image').html, /<img/);
  await assert.rejects(portable(draft, () => null), /无法读取图片/);
});

test('warnings flag missing fields, empty sections and misplaced images', () => {
  const issues = d => response({...draft, ...d}, imageURL).warnings.join('\\n');
  assert.match(issues({title: ' ', body: ''}), /标题和正文/);
  assert.match(issues({summary: '文'.repeat(121)}), /120 字/);
  assert.match(issues({body: '正文 ![图1](x.png)'}), /单独放在一行/);
  assert.match(issues({body: '## 1 第一节\n\n**结语**'}), /空章节/);
  assert.equal(issues({body: '## 1 第一节\n\n**完整的句子。**\n\n## 2 第二节\n\n正文'}), '');
});

// Independent ZIP reader checks offsets, UTF-8 flags, sizes, and STORE CRCs against Node zlib.
async function readArchive(blob) {
  assert.equal(blob.type, 'application/zip');
  const bytes = Buffer.from(await blob.arrayBuffer());
  const end = bytes.length - 22;
  assert.equal(bytes.readUInt32LE(end), 0x06054b50);
  const count = bytes.readUInt16LE(end + 10);
  const directory = bytes.readUInt32LE(end + 16);
  assert.equal(directory + bytes.readUInt32LE(end + 12), end);
  const entries = new Map();
  let cursor = directory;
  for (let i = 0; i < count; i++) {
    assert.equal(bytes.readUInt32LE(cursor), 0x02014b50);
    const pos = bytes.readUInt32LE(cursor + 42);
    assert.equal(bytes.readUInt32LE(pos), 0x04034b50);
    assert.equal(bytes.readUInt16LE(pos + 6), 0x0800);
    assert.equal(bytes.readUInt16LE(pos + 8), 0);
    assert.deepEqual(bytes.subarray(pos + 4, pos + 30), bytes.subarray(cursor + 6, cursor + 32));
    const len = bytes.readUInt16LE(pos + 26);
    const name = bytes.toString('utf8', pos + 30, pos + 30 + len);
    assert.equal(name, bytes.toString('utf8', cursor + 46, cursor + 46 + len));
    const start = pos + 30 + len;
    const data = bytes.subarray(start, start + bytes.readUInt32LE(pos + 18));
    assert.equal(data.length, bytes.readUInt32LE(pos + 22));
    assert.equal(crc32(data), bytes.readUInt32LE(pos + 14));
    assert.ok(!entries.has(name));
    entries.set(name, data);
    cursor += 46 + len;
  }
  assert.equal(cursor, end);
  return entries;
}

test('portable ZIP contains synchronized public files, separate notes, used images and cover', async () => {
  const images = new Map([[path, Buffer.from([0,255,88,1])], ['cover.jpg', Buffer.from([12,47,86])]]);
  const calls = [];
  const zip = await portable(draft, async name => {
    calls.push(name);
    return new Blob([images.get(name)]);
  });
  const entries = await readArchive(zip);
  assert.deepEqual(calls, [path, 'cover.jpg']);
  assert.deepEqual([...entries.keys()], ['article.md', 'meta.md', 'preview.html', path, 'cover.jpg']);
  for (const [name, bytes] of images) assert.deepEqual(entries.get(name), bytes);
  const article = entries.get('article.md').toString();
  const meta = entries.get('meta.md').toString();
  const preview = entries.get('preview.html').toString();
  assert.equal(article, `**标题**\n\n${draft.title}\n\n**摘要**\n\n${draft.summary}\n\n${draft.body}\n`);
  assert.ok(meta.includes(draft.title) && meta.includes(draft.summary) && meta.includes(draft.notes));
  assert.doesNotMatch(article + preview, /内部编辑备注|blob:|\/img\//);
  assert.ok(preview.includes(`src="${path}"`));
  assert.match(preview, /<title>稿件标题 &lt;&amp;&gt;<\/title>/);
  assert.match(preview, /复制正文/);
});

test('plain draft exports without an asset loader and escapes heading and article tags', async () => {
  const raw = {title: '</title><img src=x>', summary: '摘要', body: '<script>evil()</script>'};
  const entries = await readArchive(await portable(raw));
  assert.equal(entries.size, 3);
  const preview = entries.get('preview.html').toString();
  assert.doesNotMatch(preview, /<img src=x>|<script>evil/);
  assert.match(preview, /&lt;script&gt;evil/);
});
