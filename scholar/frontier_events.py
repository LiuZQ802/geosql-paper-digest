"""Public calendars and awards. CCFDDL data is community-maintained (see NOTICE)."""
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bs4 import BeautifulSoup

SITES = {
    "ccfddl": ("CCFDDL · 计算机会议", "https://ccfddl.com/conference/allconf.json"),
    "rstsm": ("RSTSM 2027 · 成都", "https://www.rstsm.net/chinese"),
    "rsde": ("RSDE 2027 · 杭州", "https://www.ais.cn/attendees/index/BBNBIV"),
    "iocgm": ("IOCGM 2027 · 线上", "https://mdpi.cn/announcements/4399"),
    "gsaw": ("中国地理学会 · 表彰奖励", "https://www.gsc.org.cn/gsc/xueshu-xueshudongtai.html?id=57"),
}
ZONE = timezone(timedelta(hours=8))
AWARDS = re.compile(r"获奖|授奖|表彰决定|得奖|奖项|奖名单|奖励|科技奖|科学奖|科学家奖|奖评|奖.*公示|激励计划|会士增选|优秀.*评选结果")


def award_stage(title):
    if re.search("公示|拟授|初评|候选人名单", title):
        return "公示或初评"
    if re.search("获奖|当选|评选结果|增选结果|授予|奖励的决定|表彰决定|授奖", title):
        return "结果公布"
    return "申报或通知"


def deadline(value, zone):
    if not isinstance(value, str) or not re.fullmatch(r"20\d\d-\d\d-\d\d \d\d:\d\d:\d\d", value):
        return None
    try:
        local = datetime.fromisoformat(value)
        if zone == "PT":
            tz = ZoneInfo("America/Los_Angeles")
        elif zone == "AoE":
            tz = timezone(timedelta(hours=-12))
        elif re.fullmatch(r"UTC([+-]\d{1,2})?", zone):
            tz = timezone(timedelta(hours=int(zone[3:] or 0)))
        else:
            return None
        return local.replace(tzinfo=tz).astimezone(ZONE)
    except (ValueError, ZoneInfoNotFoundError):
        return None


def computer(raw, add):
    cutoff = datetime.now(ZONE) - timedelta(days=30)
    for conf in json.loads(raw):
        rank = conf.get("rank", {}).get("ccf")
        if rank not in ("A", "B", "C"):
            continue
        for event in conf["confs"]:
            if int(event["year"]) < cutoff.year:
                continue
            link = event.get("link", "")
            if not re.fullmatch(r"https?://[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/?[^\s\\<>]*", link):
                continue
            net = urlsplit(link)
            if net.username or net.password or not net.hostname or not re.fullmatch(r"[a-zA-Z0-9.-]+\.[A-Za-z]{2,}", net.netloc):
                continue
            zone = event.get("timezone") or ""
            name = f"{conf['title']} {event['year']}"
            context = f"会期 {event.get('date') or '待定'} · {event.get('place') or '地点待定'}"
            rounds = event.get("timeline", [])
            for n, entry in enumerate(rounds, 1):
                tag = entry.get("comment") or (f"第 {n} 轮" if len(rounds) > 1 else "")
                for key, label in (("abstract_deadline", "摘要"), ("deadline", "投稿")):
                    time = deadline(entry.get(key), zone)
                    if not time or time < cutoff:
                        continue
                    local = time.strftime("%Y-%m-%d %H:%M:%S")
                    add([event["id"], n, key], "会议截止", f"{name}｜{tag} {label}截止".replace("｜ ", "｜"),
                        f"北京时间 {local} 截止。原时间 {entry[key]} {zone}。{context}",
                        conf["description"] + "。日期来自 CCFDDL 社区，投稿前请查阅会议官网。",
                        local[:10], "截止", ccf=rank, dueAt=time.isoformat(), official=link,
                        review="CCFDDL · 待官网核对", area=conf.get("sub", ""))


def read(key, raw, add):
    if key == "ccfddl":
        return computer(raw, add)
    soup = BeautifulSoup(raw, "html.parser")
    for el in soup.select("script,style,del,s,strike"):
        el.decompose()
    def text(el):
        return " ".join(el.get_text(" ", strip=True).split())
    if key == "gsaw":
        for a in soup.select("a.img_box[href]"):
            if not re.fullmatch(r"(?:https:)?//www\.gsc\.org\.cn/gsc/xueshuDetail\.html\?id=57&contentId=\d+", a["href"]):
                continue
            title = next(text(x) for x in a.parent.select("a") if text(x))
            stamp = re.search(r"20\d\d-\d\d-\d\d(?= 来源)", text(a.parent))[0]
            add(a["href"], "奖项动态", title, f"中国地理学会于 {stamp} 公布「{title}」。",
                "具体范围与名单请核对原文及附件。", stamp, "发布", a["href"])
        return
    line = text(soup)
    if key.upper() + " 2027" not in line:
        raise ValueError
    name = SITES[key][0]
    def stamp(match):
        return datetime(*map(int, match.groups()[:3])).date().isoformat()
    if key == "iocgm":
        end = stamp(re.search(r"摘要投稿截止日期[：:]\s*(20\d\d)年(\d+)月(\d+)日", line))
        published = re.search(r"发表时间:\s*(20\d\d-\d\d-\d\d)", line)[1]
        add("abstract", "会议截止", name + "｜摘要投稿延期",
            f"第一届国际地理信息科学线上会议的摘要投稿截止日期调整为 {end}。",
            "请查阅 Geomatics 发布的延期公告并核对提交系统。", end, "截止", publishedAt=published)
        note = "线上会议，日程以主办方公告为准。"
    else:
        note = "会议通知称出版后将提交 EI Compendex 检索，当前收录情况未核实。"
    indexed = key != "iocgm" and bool(re.search(r"提交至?\s*EI\s*Compendex", line, re.I))
    if key != "iocgm" and not indexed:
        note = "请核对会议官网的出版与检索说明。"
    dates = re.search(r"(2027)年(\d+)月(\d+)日?(?:至|[-–—])(\d+)日", line)
    if dates:
        add("opening", "学术会议", name + "｜会议日程",
            f"{name} 会期为 {dates[0]}。", note, stamp(dates), "开幕", ei=indexed,
            review="会议平台 · 待主办方核对" if key == "rsde" else "")
    limit = re.search(r"(?:本轮截稿|投稿截止|截稿日期|截稿时间)[：:\s]*(20\d\d)年(\d+)月(\d+)日", line)
    if limit:
        add("submission", "会议截止", name + "｜本轮截稿",
            f"{name} 本轮截止日期为 {stamp(limit)}。", note, stamp(limit), "截止", ei=indexed,
            review="会议平台 · 待主办方核对" if key == "rsde" else "")
