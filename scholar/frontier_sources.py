"""Additional public indexes. No user-controlled hosts or off-domain downloads."""
import json
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from .frontier_events import AWARDS

ZONE = timezone(timedelta(hours=8))
JOURNALS = {
    **{code: (code + " · 专刊", f"https://www.sciencedirect.com/journal/{slug}/about/call-for-papers")
       for code, slug in {
           "ISPRS JPRS": "isprs-journal-of-photogrammetry-and-remote-sensing",
           "RSE": "remote-sensing-of-environment",
           "JAG": "international-journal-of-applied-earth-observation-and-geoinformation",
           "IPM": "information-processing-and-management",
           "ESWA": "expert-systems-with-applications",
           "KBS": "knowledge-based-systems",
           "ISPRS Open": "isprs-open-journal-of-photogrammetry-and-remote-sensing",
       }.items()},
    **{code: (code + " · 专题", f"https://www.tandfonline.com/journals/{slug}20/collections")
       for code, slug in {"IJGIS": "tgis", "GSIS": "tgsi", "IJDE": "tjde", "BED": "tbed"}.items()},
    "TGIS": ("TGIS · Transactions in GIS", "https://onlinelibrary.wiley.com/journal/14679671"),
    "GRSM": ("GRSM · 专刊", "https://www.grss-ieee.org/publications/author-resources/grsm-special-issue-calls/"),
    "TGRS": ("TGRS / TGARS · 期刊动态", "https://www.grss-ieee.org/publications/transactions-on-geoscience-remote-sensing/"),
    "IJGI": ("ISPRS IJGI · 专刊", "https://www.mdpi.com/journal/ijgi/special_issues"),
    "RS": ("Remote Sensing · 专刊", "https://www.mdpi.com/journal/remotesensing/special_issues"),
}
REPOS = {
    "geers": ("Google Earth Engine API", "google/earthengine-api"),
    "gmaps": ("Google Maps JS 加载器", "googlemaps/js-api-loader"),
    "tencent": ("腾讯位置服务 · Android 示例", "TencentLBS/TencentMapDemo_Android"),
    "l7": ("AntV · L7 地理可视化", "antvis/L7"),
}
FEEDS = {
    "grssnews": ("IEEE GRSS · 动态", "https://www.grss-ieee.org/feed/"),
    "clarpress": ("Clarivate · JCR", "https://ir.clarivate.com/rss/PressRelease.aspx?LanguageId=1"),
    "google3": ("Google Maps · 产品博客", "https://blog.google/products-and-platforms/products/maps/rss/"),
}
# Only discovery, never treated as a verified publisher notice.
SEARCH = {
    "elsevierIndex": ("ScienceDirect · 征稿线索", "www.sciencedirect.com",
                      'site:sciencedirect.com ("call for papers" OR "special issue") '
                      '("remote sensing" OR "photogrammetry" OR "geoinformation" OR "expert systems with applications" '
                      'OR "knowledge-based systems" OR "information processing & management")'),
    "tfIndex": ("Taylor & Francis · 征稿线索", "think.taylorandfrancis.com",
                'site:think.taylorandfrancis.com ("geographical information science" OR "geo-spatial information science" '
                'OR "digital earth" OR "big earth data")'),
    "wileyIndex": ("Wiley · 征稿线索", "onlinelibrary.wiley.com",
                   'site:onlinelibrary.wiley.com "transactions in GIS" "special issue"'),
    "talentIndex": ("高校院所 · 人才线索", "edu.cn",
                    'site:edu.cn (遥感 OR 地理信息 OR 测绘) (杰青 OR 优青 OR 青年科学基金项目 OR 当选院士)'),
}
SITES = {
    **{k: (label, "https://news.google.com/rss/search?" + urlencode({
        "q": query + " when:30d", "hl": "zh-CN" if k == "talentIndex" else "en-US",
        "gl": "CN" if k == "talentIndex" else "US", "ceid": "CN:zh-Hans" if k == "talentIndex" else "US:en"
    })) for k, (label, _, query) in SEARCH.items()},
    **JOURNALS, **FEEDS,
    **{k: (title, f"https://api.github.com/repos/{repo}/" +
           ("commits" if k == "tencent" else "releases") + "?per_page=5") for k, (title, repo) in REPOS.items()},
    "baidulog": ("百度地图 · JSAPI", "https://lbsyun.baidu.com/docs/jsapi/jsapi4/changelog"),
    "amap2": ("高德地图 · JS API", "https://lbs.amap.com/api/javascript-api-v2/changelog"),
    "ganos": ("阿里云 · Ganos 时空数据库", "https://help.aliyun.com/zh/polardb/polardb-for-postgresql/space-time-engine-version-release-record-pg-space-time-engine-version-release-record/"),
    "cas3": ("中国科学院 · 院士增选", "https://yszx.casad.cas.cn/tzgg/"),
    "cae2": ("中国工程院 · 院士增选", "https://www.cae.cn/cae/html/main/col245/column_245_1.html"),
    "nsfc3": ("国家自然科学基金委 · 业务资讯", "https://www.nsfc.gov.cn/p1/3381/2822/tzsm1.html"),
    "air": ("中科院空天院 · 综合新闻", "https://aircas.cas.cn/dtxw/zhxw/"),
    "air2": ("中科院空天院 · 科研动态", "https://aircas.cas.cn/dtxw/kydt/"),
    "igs": ("中科院地理资源所", "https://igsnrr.cas.cn/news/zhxw/"),
    "las": ("中科院文献情报中心 · 通知", "https://las.cas.cn/news/tzgg/"),
    "yg": ("遥感学报 · 专刊与会议", "https://www.ygxb.ac.cn/cn"),
    "csnotice": ("中国测绘学会 · 会议与征文", "https://www.csgpc.org/list/108.html"),
    "gsc2": ("中国地理学会 · 会议通知", "https://www.gsc.org.cn/gsc/xueshu-xueshudongtai.html?id=54"),
    "cpgis": ("Geoinformatics 2027 · 兰州", "https://www.cpgis.org/News/ShowContent.aspx?ID=6107"),
    "igugis": ("IGU 2027 · AI 与地理学", "https://ai-geography.sciencesconf.org/"),
}
DATE = r"20\d\d-\d\d-\d\d"
TALENT = r"院士增选|当选.*院士|杰青|优青|杰出青年|优秀青年|青年科学基金.*[ABＡＢ]类|集中接收申请项目评审结果"
SPECIAL = r"special issues?|call for papers|article collection|专刊|征稿|专辑"
DEADLINE = re.compile(r"(摘要提交|摘要投稿|论文提交|论文投稿|论文征集|摘要征集|投稿|征稿|报名|注册|回执|缴费|截稿|提交摘要)"
                      r"(?:时间|日期)?(?:截止|截至|最晚)(?:时间|日期)?[为至:：]*"
                      r"(20\d{2})[年./-](\d{1,2})[月./-](\d{1,2})日?")


def text(el):
    return " ".join(el.get_text(" ", strip=True).split())


def cutoff_rows(body):
    """Dates tied to named stages only. Do not infer a deadline from conference dates."""
    events = {}
    for match in DEADLINE.finditer(re.sub(r"\s+", "", body)):
        stage = match[1]
        stamp = datetime(*map(int, match.groups()[1:])).date().isoformat()
        events.setdefault(stage, set()).add(stamp)
    return events


def read(key, raw, add):
    name, url = SITES[key]
    if key in REPOS:
        repo = REPOS[key][1]
        results = json.loads(raw)
        if not results or not isinstance(results, list):
            raise ValueError
        for item in results[:5]:
            link = item["html_url"]
            if not link.lower().startswith(f"https://github.com/{repo.lower()}/"):
                raise ValueError
            if key == "tencent":
                commit = item["commit"]
                when = commit["committer"]["date"]
                title = "示例代码更新 · " + commit["message"].splitlines()[0][:75]
                note = "这是示例仓库的提交记录，不代表 SDK 正式发布。"
            else:
                if item.get("draft") or not item.get("published_at"):
                    continue
                when = item["published_at"]
                tag = item["tag_name"]
                preview = item.get("prerelease") or re.search(r"rc|alpha|beta|dev|canary", tag, re.I)
                title = ("预发布 " if preview else "版本发布 ") + tag
                note = "升级前请查阅该版本的变更记录，核对依赖与兼容性。"
            instant = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(ZONE)
            stamp = instant.date().isoformat()
            add(link, "厂商动态", name + "｜" + title, f"{stamp}，{name}官方仓库有新记录：{title}。",
                note, stamp, "发布", link, publishedAt=instant.isoformat() if key != "tencent" else "")
        return
    if key in SEARCH:
        channel = ElementTree.fromstring(raw).find("./channel")
        if channel is None or not channel.findtext("title"):
            raise ValueError
        for item in channel.findall("item")[:15]:
            source = item.find("source")
            if source is None:
                continue
            host = urlsplit(source.get("url", "")).hostname or ""
            expected = SEARCH[key][1]
            if host != expected and not host.endswith("." + expected):
                continue
            title = item.findtext("title").strip()
            stamp = parsedate_to_datetime(item.findtext("pubDate")).astimezone(ZONE).date().isoformat()
            link = item.findtext("link").strip()
            add(title, "院士与基金" if key == "talentIndex" else "专刊征稿", title,
                f"检索来源 {host}，索引日期 {stamp}。", "需打开官网核实标题、日期和适用范围。",
                stamp, "索引", link, review="检索线索，未核实")
        return
    if key in FEEDS:
        items = ElementTree.fromstring(raw).findall("./channel/item")
        if not items:
            raise ValueError
        for item in items[:25]:
            title = item.findtext("title").strip()
            if key == "clarpress" and not re.search(r"Journal Citation Reports|\bJCR\b", title, re.I):
                continue
            instant = parsedate_to_datetime(item.findtext("pubDate"))
            stamp = instant.astimezone(ZONE).date().isoformat() if instant.tzinfo else instant.date().isoformat()
            link = item.findtext("link").strip()
            kind = "期刊评价" if key == "clarpress" else "厂商动态"
            if key == "grssnews":
                kind = "专刊征稿" if re.search(SPECIAL, title, re.I) else "领域动态"
                if kind != "专刊征稿" and not re.search("conference|workshop|symposium|webinar|satellite|data challenge", title, re.I):
                    continue
            add(link, kind, title,
                f"{name}于 {stamp} 发布「{title}」。", "具体适用范围及变化请查阅原文。", stamp, "发布", link,
                publishedAt=instant.astimezone(ZONE).isoformat() if instant.tzinfo else stamp)
        return
    soup = BeautifulSoup(raw, "html.parser")
    for el in soup.select("script,style,del,s,strike"):
        el.decompose()
    if key == "GRSM":
        sections = text(soup).split("Open special issues", 1)
        if len(sections) != 2 or "Closed special issues" not in sections[1]:
            raise ValueError
        opened = sections[1].split("Closed special issues")[0]
        for a in soup.select('a[href$=".pdf" i]'):
            box = text(a.parent)
            topic = re.search(r'Special issue on [“"](.+?)[”"]', box, re.I)
            if not topic or box not in opened:
                continue
            add(a["href"], "专刊征稿", "GRSM｜" + topic[1],
                f"IEEE GRSM 官网将「{topic[1]}」列为开放专刊。",
                "请核对征稿文件中的白皮书与全文提交要求，分阶段安排投稿。", "", "官网开放",
                secondary=a["href"])
    elif key in ("IJGI", "RS"):
        for a in soup.select('a[href*="/special_issues/"]'):
            line = text(a)
            match = re.match(r"Open for Submission (.+?) (?:Guest Editors?:|Guest Editors? |\d+ articles?|Viewed by|Deadline:)", line)
            deadline = re.search(r"Deadline: (\d+ \w+ 20\d\d)", line)
            if not match or not deadline:
                continue
            end = datetime.strptime(deadline[1], "%d %B %Y").date().isoformat()
            title = match[1]
            add(a["href"], "专刊征稿", key + "｜" + title,
                f"{name.split(' · ')[0]} 专刊「{title}」列出的截稿日期为 {end}。",
                "投稿前请查看专刊范围、文章类型、费用和具体截止时间。", end, "截稿", a["href"])
    elif key in JOURNALS:
        if not re.search(SPECIAL, text(soup), re.I):
            raise ValueError
        for anchor in soup.select("a[href]"):
            href = anchor["href"]
            title = text(anchor)
            if len(title) < 14 or not re.search(r"/special[-_]issues?/|/collections?/[^/]+|/topic/|/page/.*call|/cfp/|\.pdf$", href, re.I):
                continue
            if href.lower().endswith(".pdf") and not re.search(SPECIAL, title, re.I):
                continue
            add(href, "专刊征稿", f"{key}｜{title}", f"{name}页面列有「{title}」。",
                "请确认征稿状态、投稿范围及时间。", "", "未注明", href, review="征稿状态待核对")
    elif key == "cpgis":
        for pattern, stage in [("Abstract or Full Paper Submission Deadline", "摘要或全文投稿"),
                               ("Early-Bird Registration Deadline", "早鸟注册")]:
            match = re.search(pattern + r":\s*(\w+ \d+, 20\d\d)", text(soup))
            if match:
                end = datetime.strptime(match[1], "%B %d, %Y").date().isoformat()
                add(stage, "会议截止", name + "｜" + stage + "截止",
                    f"CPGIS 的 Geoinformatics 2027 会议通知列出的{stage}截止日期为 {end}。",
                    f"对应通知中的 {pattern}。请以会议最新通知及提交系统的时区为准。", end, "截止")
    elif key == "igugis":
        match = re.search(r"Paper Proposal Deadline\s*:\s*(\w+) (\d+)(?:st|nd|rd|th)?[,]? (20\d\d)", text(soup))
        if not match:
            raise ValueError
        end = datetime.strptime(" ".join(match.groups()), "%B %d %Y").date().isoformat()
        add("proposal", "会议截止", name + "｜论文提案截止",
            f"IGU 人工智能与地理学主题会议的论文提案提交截止日期为 {end}。",
            "官网列明的是 Paper Proposal Deadline，具体提交时刻请核对会议系统。", end, "截止")
    elif key == "csnotice":
        anchors = soup.select('li .title a[href^="/detail/"]')
        if not anchors:
            raise ValueError
        for a in anchors:
            title = text(a)
            if "拟推荐" in title or not re.fullmatch(r"/detail/\d+\.html", a["href"]) or not (re.search("会议|年会|论坛|征文|研讨会|征稿|大会", title) or AWARDS.search(title)):
                continue
            stamp = re.search(DATE, text(a.parent.parent))[0]
            add(a["href"], "专刊征稿" if "专刊" in title else "学术会议", title,
                f"中国测绘学会于 {stamp} 列出「{title}」。", "请核对公告与后续通知。", stamp, "发布", a["href"])
    elif key == "gsc2":
        for a in soup.select("a.img_box[href]"):
            if not re.fullmatch(r"(?:https:)?//www\.gsc\.org\.cn/gsc/xueshuDetail\.html\?id=54&contentId=\d+", a["href"]):
                continue
            title = next(text(x) for x in a.parent.select("a") if text(x))
            stamp = re.search(DATE + r"(?= 来源)", text(a.parent))[0]
            add(a["href"], "学术会议", title, f"{stamp}，中国地理学会刊登「{title}」。",
                "请查阅参会要求、日程和后续通知。", stamp, "发布", a["href"])
    elif key in ("baidulog", "amap2"):
        for h in soup.select("h5" if key == "baidulog" else "h2")[:10]:
            m = re.search(DATE, text(h).replace("/", "-"))
            if not m:
                continue
            stamp = m[0]
            parts = []
            for sibling in h.find_next_siblings():
                if sibling.name == h.name:
                    break
                if sibling.name in ("p", "ul", "ol", "h3"):
                    parts.append(text(sibling))
            note = " ".join(parts)[:105]
            add(text(h), "厂商动态", f"{name}｜{stamp} 更新", f"{name}更新日志列出了 {stamp} 的变更。",
                note or "请查阅对应版本的更新说明。", stamp, "发布")
    elif key == "ganos":
        for h in soup.select("h2,h3"):
            if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", text(h)):
                title = name + " " + text(h)
                add(title, "厂商动态", title, "阿里云时空数据库版本记录列出 " + title + "。",
                    text(h.find_next("table"))[:95], "", "未注明", review="版本日期待核对")
                break
    elif key == "yg":
        for a in soup.select("a[href]"):
            title = text(a)
            if not re.search("专刊|征稿|论坛.*通知", title):
                continue
            box = text(a.parent.parent)
            m = re.search(r"(20\d\d)年(\d+)月(\d+)日", box) if len(box) < 160 else None
            stamp = datetime(*map(int, m.groups())).date().isoformat() if m else ""
            add(title, "专刊征稿" if re.search("专刊|征稿", title) else "学术会议", title,
                f"《遥感学报》官网列出「{title}」。", "请核实当前是否开放征稿或报名。", stamp,
                "发布" if stamp else "未注明", review="状态待核对")
    else:
        recognized = False
        for a in soup.select("a[href]"):
            title = text(a)
            if len(title) < 6:
                continue
            parent = text(a.parent.parent if key == "nsfc3" else a.parent)
            m = re.search(DATE, parent)
            if not m or len(parent) > 200 or not re.search(r"\.(?:html?|shtml)$", a["href"]):
                continue
            recognized = True
            kind = "领域动态"
            if re.search(TALENT, title):
                kind = "院士与基金"
            elif AWARDS.search(title):
                kind = "奖项动态"
            elif re.search("分区表|期刊分区|期刊评价|期刊引证|JCR", title, re.I):
                kind = "期刊评价"
            elif re.search("专刊征稿|专辑征稿|专题征稿", title):
                kind = "专刊征稿"
            elif re.search("学术会议通知|大会征文|年会通知|研讨会通知", title):
                kind = "学术会议"
            elif key not in ("igs", "air2") or not re.search("遥感|空间信息|地理信息|地球观测|地理空间|卫星|测绘|空间分析|时空|地表|地理大数据", title):
                continue
            review = "需核对学科与公告阶段" if kind == "院士与基金" else ""
            add(a["href"], kind, title, f"{name}于 {m[0]} 列出「{title}」。",
                "请查阅公告全文及随附材料。", m[0], "发布", a["href"], review=review)
        if not recognized:
            raise ValueError
