// Browser counterpart of scholar/wechat_layout.py. No DOM or network needed for rendering.
export const THEMES = Object.freeze({
  '深海蓝': '#1F3864', '松林绿': '#2E5339', '勃艮第红': '#7B2D26', '湖水青': '#167C80'
});
export const DEFAULT = THEMES['深海蓝'];

const title = p => p.title_zh || p.title || '';
const lead = p => (p.digest?.tldr || p.abstract_zh || p.abstract || p.one_liner || '').trim();
const lines = value => Array.isArray(value) ? value.join('\n\n') : value || '';
const links = p => [['code_url', '项目地址'], ['url', '论文链接']]
  .filter(([key]) => /^https?:\/\/[^\s<>"']+$/i.test(p[key] || ''))
  .map(([key, label]) => `**${label}**\n\n${p[key]}`).join('\n\n');

function summary(text) {
  const chars = Array.from(text);
  if (chars.length <= 120) return text;
  const head = chars.slice(0, 120).join('');
  const end = Math.max(head.lastIndexOf('。'), head.lastIndexOf('. '));
  return end > 20 ? head.slice(0, end + 1) : chars.slice(0, 119).join('') + '…';
}

export function figureCaption(item, label) {
  return (item.note || item.caption || label || '').trim()
    .replace(/^(?:图|表|Figure|Fig\.?)\s*\d+[.:：]?\s*/i, '')
    .replace(/[\s*]+/g, ' ').trim() || label;
}

export function withFigure(body, name, caption) {
  const section = body.search(/^(?:## |\*\*(?:研究发现|研究摘要|本文引用信息|结语)\*\*)/m);
  const at = section < 0 ? body.length : section;
  return (body.slice(0, at).trimEnd() + `\n\n![图1](${name})\n\n**图1** ${caption}\n\n`
    + body.slice(at).trimStart()).trim();
}

export function template(kind, selected) {
  if (kind === 'blank') return {};
  if (!selected?.length || !['roundup', 'brief', 'feature'].includes(kind)) {
    throw new Error('请选择论文和模板');
  }
  if (kind === 'roundup') {
    return {
      title: `地学论文速递｜${selected.length}篇研究精选`,
      summary: summary(selected.map(title).join('、')),
      body: selected.map((p, i) => `## ${i + 1} ${title(p)}\n\n${lead(p)}\n\n${links(p)}`).join('\n\n'),
      notes: '合辑按所选顺序编排。请逐篇核对原文、链接和发表状态。'
    };
  }
  if (selected.length !== 1) throw new Error('单篇模板只能选择一篇论文');
  const [p] = selected;
  const d = p.digest || {};
  const post = d.post || {};
  const intro = post.lead || lead(p);
  const parts = ['**内容导读**', intro, links(p)];
  if (kind === 'feature') {
    const sections = [['研究问题', d.problem], ['研究方法', d.method], ['实验与证据', d.evidence],
      ['研究价值', d.value], ['适用范围', d.limitations]];
    sections.forEach(([label, content], i) => parts.push(`## ${i + 1} ${label}`, lines(content)));
    parts.push('**结语**');
    if (post.closing) parts.push(post.closing);
  } else if (d.evidence?.length) {
    parts.push('**研究发现**', Array.isArray(d.evidence) ? d.evidence[0] : d.evidence);
  } else if (p.abstract_zh && p.abstract_zh !== lead(p)) {
    parts.push('**研究摘要**', p.abstract_zh);
  }
  const citation = [p.authors?.join(', '), p.title, p.url].filter(Boolean).join('. ');
  if (citation) parts.push('**本文引用信息**', citation);
  return {
    title: post.title || title(p), summary: summary(intro), body: parts.join('\n\n'), sourceUrl: p.url || '',
    notes: `据${p.date || ''}日报整理，未重新核对原文。请检查导读、数据、出处和引用格式。精读模板的空章节需补写，可使用 AI 起草。`
  };
}

const image = /^!\[([^\]\n]*)\]\(([^)\n]+)\)$/;
const tokens = /\*\*(.+?)\*\*|\*([^*\n]+)\*|\[([^\[\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"'，。]+)/g;
const escape = text => String(text).replace(/[&<>"']/g, ch => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#x27;'
})[ch]);

// Validate both the draft's allowlist and the archive path. No remote or traversing filenames.
function approved(draft, name) {
  return Array.isArray(draft.assets) && draft.assets.includes(name)
    && /^(?:figures\/)?[\p{L}\p{N}_-][\p{L}\p{N}_. -]*\.(?:png|jpe?g|gif|webp)$/iu.test(name);
}

function referenced(draft) {
  const paths = new Set();
  for (const [, name] of draft.body.matchAll(/!\[[^\]\n]*\]\(([^)\n]+)\)/g)) paths.add(name);
  if (draft.cover) paths.add(draft.cover);
  return [...paths];
}

function inline(text, color) {
  let html = '', last = 0;
  for (const match of text.matchAll(tokens)) {
    const [token, strong, italic, label, url, plain] = match;
    html += escape(text.slice(last, match.index));
    if (strong) html += `<strong style="color:${color};font-weight:700">${escape(strong)}</strong>`;
    else if (italic) html += `<em>${escape(italic)}</em>`;
    else html += `<a style="color:${color};word-break:break-all" href="${escape(url || plain)}">${escape(label || plain)}</a>`;
    last = match.index + token.length;
  }
  return html + escape(text.slice(last));
}

function theme(draft) {
  const color = draft.color ?? DEFAULT;
  if (!Object.values(THEMES).includes(color)) throw new Error('请选择有效主题色');
  return color;
}

// Only a trusted resolver can supply image src. Omit it to generate the clipboard markers.
function render(draft, resolve) {
  const color = theme(draft);
  const out = ['<section style="font-size:16px;color:#282e38;line-height:1.8;letter-spacing:0.4px;word-break:break-word">'];
  for (const raw of draft.body.split(/\r\n?|\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const img = image.exec(line);
    const heading = /^(?:#{1,3}\s+(.+)|\*\*(.+?)\*\*)$/.exec(line);
    if (img) {
      const [, alt, name] = img;
      const src = approved(draft, name) && resolve?.(name);
      if (src) {
        out.push(`<img src="${escape(src)}" alt="${escape(alt)}" style="display:block;width:100%;height:auto;margin:14px auto 6px">`);
      } else {
        out.push(`<p style="color:${color};text-align:center">【配图 ${escape(name)}】</p>`);
      }
    } else if (/^\*\*(图|表|演示)\s*\d+/.test(line)) {
      out.push(`<p style="text-align:center;font-weight:bold;font-size:14px;line-height:1.6;margin:6px 0 12px">${inline(line, color)}</p>`);
    } else if (heading && (heading[1] || (!heading[2].includes('**') && !/[。！？]$/.test(heading[2])))) {
      const text = heading[1] || heading[2];
      const numbered = /^(\d+)[.、]?\s+(.+)$/.exec(text);
      if (numbered) {
        out.push(`<h2 style="font-size:17px;line-height:1.6;color:${color};margin:24px 0 12px">`
          + `<span style="display:inline-block;background-color:${color};color:white;font-size:14px;padding:1px 8px;border-radius:12px;margin-right:8px">${numbered[1]}</span>`
          + inline(numbered[2], color) + '</h2>');
      } else {
        out.push(`<h1 style="font-size:18px;color:${color};border-left:4px solid ${color};padding-left:10px;line-height:1.4;margin:24px 0 14px">${inline(text, color)}</h1>`);
      }
    } else {
      out.push('<p style="margin:0 0 16px;font-size:16px;line-height:1.8">'
        + inline(line.replace(/^[-*]\s+/, '• '), color) + '</p>');
    }
  }
  return out.join('\n') + '</section>';
}

function warnings(draft, missing) {
  const issues = [];
  if (!draft.title?.trim() || !draft.body.trim()) issues.push('请补充标题和正文');
  if (!draft.summary?.trim() || Array.from(draft.summary).length > 120) issues.push('分享摘要建议填写 1 至 120 字');
  if (missing || referenced(draft).some(name => !approved(draft, name))) {
    issues.push('有配图未导入，请检查素材和图片路径');
  }
  const rows = draft.body.split(/\r\n?|\n/).map(s => s.trim()).filter(Boolean);
  if (rows.some(s => s.includes('![') && !image.test(s))) issues.push('请将每张图片的 Markdown 单独放在一行');
  const section = /^(?:## .+|\*\*(?:内容导读|结语|研究发现|论文链接|本文引用信息)\*\*)$/;
  const next = /^(?:## |\*\*(?:内容导读|结语|论文链接|项目地址|本文引用信息|研究发现)\*\*$)/;
  if (rows.some((s, i) => section.test(s) && (!rows[i+1] || next.test(rows[i+1])))) {
    issues.push('有空章节，请补写或删除');
  }
  return issues;
}

export function response(draft, imageUrl) {
  const urls = new Map();
  const html = render(draft, name => {
    if (!urls.has(name)) {
      const url = imageUrl?.(name);
      urls.set(name, typeof url === 'string' && url.startsWith('blob:') ? url : '');
    }
    return urls.get(name);
  });
  return {draft, html, copy: render(draft), warnings: warnings(draft, [...urls.values()].includes(''))};
}

function preview(draft, title, summary) {
  return `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escape(title)}</title><style>body{margin:30px auto;max-width:680px;padding:0 20px;font-family:sans-serif}
button{background:${theme(draft)};color:white;border:none;padding:10px;cursor:pointer}</style>
<h2 id="title">${escape(title)}</h2><button onclick="copyBlock('title',this)">复制标题</button>
<p id="summary">${escape(summary)}</p><button onclick="copyBlock('summary',this)">复制摘要</button>
<button onclick="copyBlock('copy',this)">复制正文</button> 配图请按标记手动上传
<main>${render(draft, name => name)}</main><div id="copy" hidden>${render(draft)}</div>
<script>function copyBlock(id,b){const el=document.getElementById(id),r=document.createRange(),s=getSelection();
el.hidden=false;r.selectNodeContents(el);s.removeAllRanges();s.addRange(r);
try{b.textContent=document.execCommand('copy')?'已复制':'请手动复制'}
finally{s.removeAllRanges();if(id==='copy')el.hidden=true}}</script></html>`;
}

// ZIP STORE keeps original PNG / JPEG / GIF bytes intact, without a network dependency.
const utf8 = new TextEncoder();
const crcTable = Uint32Array.from({length: 256}, (_, n) => {
  for (let i = 0; i < 8; i++) n = (n >>> 1) ^ ((n & 1) ? 0xedb88320 : 0);
  return n;
});

function crc32(bytes) {
  let crc = 0xffffffff;
  for (const b of bytes) crc = (crc >>> 8) ^ crcTable[(crc ^ b) & 255];
  return (crc ^ 0xffffffff) >>> 0;
}

// The central and local headers have the same fields from "version needed" through "extra length".
function header(name, data) {
  const local = new DataView(new ArrayBuffer(30));
  local.setUint32(0, 0x04034b50, true);
  local.setUint16(4, 20, true);
  local.setUint16(6, 0x0800, true); // UTF-8 file names
  local.setUint16(12, 0x0021, true); // DOS date 1980-01-01
  local.setUint32(14, crc32(data), true);
  local.setUint32(18, data.length, true);
  local.setUint32(22, data.length, true);
  local.setUint16(26, name.length, true);
  return local;
}

async function zip(files) {
  const parts = [], directory = [];
  let offset = 0, size = 0;
  if (files.length >= 65535) throw new Error('稿件中的图片数量过多');
  for (const [path, content] of files) {
    const name = utf8.encode(path);
    const data = typeof content === 'string' ? utf8.encode(content) : new Uint8Array(await content.arrayBuffer());
    if (name.length >= 65535 || offset + size + data.length + name.length * 2 + 98 >= 0xffffffff) {
      throw new Error('导出包过大，请减少图片或缩短文件名');
    }
    const local = header(name, data);
    const central = new DataView(new ArrayBuffer(46));
    central.setUint32(0, 0x02014b50, true);
    central.setUint16(4, 20, true);
    new Uint8Array(central.buffer).set(new Uint8Array(local.buffer, 4), 6);
    central.setUint32(42, offset, true);
    parts.push(local, name, typeof content === 'string' ? data : content);
    directory.push(central, name);
    offset += local.byteLength + name.length + data.length;
    size += central.byteLength + name.length;
  }
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, files.length, true);
  end.setUint16(10, files.length, true);
  end.setUint32(12, size, true);
  end.setUint32(16, offset, true);
  return new Blob([...parts, ...directory, end], {type: 'application/zip'});
}

export async function portable(draft, loadImage) {
  const title = draft.title.trim(), summary = draft.summary.trim();
  const names = referenced(draft);
  if (names.some(name => !approved(draft, name))) throw new Error('导出前请补齐素材或移除失效的图片引用');
  const files = [
    ['article.md', `**标题**\n\n${title}\n\n**摘要**\n\n${summary}\n\n${draft.body.trim()}\n`],
    ['meta.md', `**建议标题**\n\n${title}\n\n**建议分享摘要**\n\n${summary}\n\n**封面卡片图**\n\n${draft.cover || '未指定'}\n\n**编辑备注**\n\n${draft.notes || ''}\n`],
    ['preview.html', preview(draft, title, summary)]
  ];
  for (const name of names) {
    const blob = await loadImage(name);
    if (!(blob instanceof Blob) || !blob.size) throw new Error(`无法读取图片 ${name}`);
    files.push([name, blob]);
  }
  return zip(files);
}
