#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
卡农论坛「放水信号」监控
=====================================
原理（跟群里那个机器人一样）：
  定时抓【羊毛交流】板块最新帖子列表
  · 统计滑动窗口内（默认10分钟）的发帖数量
  · 匹配"放水关键词"：人人、速度、毕业、拿下、还有、有水、秒批...
  · 多词共振加分：短时间出现多个不同关键词 → 更可能是真放水
  · 综合分数超阈值 → 判定为放水信号，推送通知

判定逻辑：
  基础分 = 命中关键词数 × 权重
  速度分 = 窗口内发帖数 / 平时发帖数（突增倍数）
  共振分 = 窗口中不同关键词种类数
  综合分 >= 阈值 就通知

用法：
  python3 kanong_monitor.py          持续监控
  python3 kanong_monitor.py once     只查一次
  python3 kanong_monitor.py test     本地自测解析

依赖：只用标准库
"""
import json
import os
import re
import ssl
import sys
import time
import threading
import urllib.parse
import urllib.request
import http.cookiejar

# ==================== 配置 ====================
BASE = "https://www.51kanong.com"
# 羊毛交流板块
# 羊毛交流（发帖快，但需过滤噪音）
BOARD = "/yh-169-1.htm"
# 羊毛专区（已人工审核，质量高但延迟大）—— 用作交叉验证
BOARD_VERIFIED = "/yh-282-1.htm"

# 多久看一次（秒）。建议 60~90，太快容易被站方拦
INTERVAL = 5

# 滑动窗口（分钟）：统计这段时间内的帖子
WINDOW_MIN = 3

# 触发阈值：综合分 >= 这个数就通知
THRESHOLD = 7.5

# 单帖达到此分数立即推送（抢时间，不等综合分）
URGENT_SCORE = 13.0

# ---------- 放水关键词（命中即计分） ----------
KEYWORDS = {
    # === 线报标准词（羊毛专区97%含"活动"）===
    "活动": 4.0,
    "新活动": 4.5,
    "立减": 3.0,
    "立减金": 3.5,
    "抽奖": 3.0,
    "红包": 3.0,
    "优惠券": 3.0,
    "券包": 3.0,
    "有礼": 3.0,
    "好礼": 3.0,
    "报名": 3.0,
    # === 口语化毛帖（羊毛交流常见）===
    "毛": 2.5,
    "羊毛": 3.0,
    "润": 2.5,
    "撸": 3.0,
    "白嫖": 3.0,
    "免费": 2.0,
    "送": 1.5,
    "到账": 2.5,
    "提现": 2.5,
    "能到": 2.5,
    "可以弄": 2.5,
    "更新": 2.0,
    "新出": 3.0,
    "刚出": 3.0,
    "能领": 3.0,
    "领到": 2.5,
    "收到": 1.5,
    "到账了": 3.0,
    "有水": 3.5,
    "放水": 4.0,
    "刚中": 3.0,
    "必中": 3.0,
    "人人": 2.5,
    "速度": 2.5,
    "快去": 2.5,
    "名额": 2.0,
    "限量": 2.0,
    "还有": 2.0,
    "大毛": 3.5,
    "小毛": 2.5,
    "无门槛": 2.5,
    # === 平台/参与方式 ===
    "小程序": 2.5,
    "APP": 2.0,
    "公众号": 2.0,
    "扫码": 2.5,
    "入口": 2.0,
    "链接": 2.0,
    "积分": 2.0,
    "签到": 2.0,
    # === 话费/充值（主人特别关注）===
    "话费": 6.0,
    "花费": 5.0,       # 谐音
    "化费": 5.0,       # 谐音
    "画费": 5.0,       # 谐音
    "充话费": 6.0,
    "充值": 4.0,
    "冲值": 4.0,       # 谐音
    "充话": 5.0,
    "话费券": 6.0,
    "话费红包": 6.0,
    "话费充值": 6.0,
    "电信": 3.0,
    "联通": 3.0,
    "移动": 2.5,
    "中国移动": 3.5,
    "中国电信": 3.5,
    "中国联通": 3.5,
    "三网": 4.0,
    # === 交易变现词（出/收/回血）===
    "出话费": 8.0,     # 明确出话费
    "收话费": 8.0,     # 有人收
    "T出来": 4.0,      # 变现
    "t出来": 4.0,
    "能T": 4.0,
    "变现": 3.5,
    "回血": 3.0,
    "折出": 4.0,
    "几折": 3.5,
    "收的": 3.0,
    "有收": 3.5,

    # === 信用卡/银行活动 ===
    "信用卡": 3.0,
    "银行": 1.5,
    "借记卡": 2.5,
    "储蓄卡": 2.5,
    "首绑": 3.0,
    "首刷": 3.0,
    "消费达标": 3.0,
    "满减": 2.5,
    "返现": 3.0,
    "立返": 3.0,
    "返红包": 3.0,
}

# ---------- 排除词（含这些的帖子不算） ----------
EXCLUDE = [
    # === 收话费类（别人收的，跟主人无关）===
    "收话费", "收话", "收一张", "收购", "求购", "有收", "谁收", "大量收",

    # === 提问/吐槽（补充）===
    "没有", "怎么", "为啥", "为什么", "是不是", "能不能", "可不可以",
    "求教", "问下", "问问", "谁知道", "大佬", "老哥", "在线等",

    # === 提问类（含"吗"的一律视为提问）===
    "吗", "么？", "？", "?", "请问", "求问", "怎么弄", "什么意思", "咋搞", "怎么搞", "咋办", "怎么办",
    "求助", "请教", "虚心请教", "问一下", "有人知道", "老哥知道", "能不能",
    "可以吗", "行不行", "有没有人", "谁知道", "啥情况", "怎么了", "怎么回事",
    # === 抱怨/吐槽类 ===
    "被骗", "投诉", "举报", "坑了", "当猴耍", "被耍", "垃圾", "垃圾玩意",
    "恶心", "无语", "气死", "服了", "无语了", "什么玩意", "牛笔", "牛批",
    "消失了", "没了", "不见了", "失效了", "失败了",
    # === 闲聊/无关 ===
    "回收", "多少钱收", "有收的", "要的来", "留鱼", "出货", "卖出",
    "新人", "报道", "升级", "签到打卡", "水一贴", "顶一下",
    # === 已完成/过时 ===
    "已经结束", "早没了", "过期了", "下架了",
]

# ---------- 推送配置 ----------
MAIL_TO = "692891885@qq.com"
MAIL_SMTP = "smtp.qq.com"
MAIL_PORT = 465
MAIL_USER = "692891885@qq.com"
MAIL_PASS = "fdarahrbgnfpbcci"

DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=e155da1844c3ca81cc3cf73fa0bd2cb940114ebcf7d6ef981c888513c36296f7"
DINGTALK_SECRET = "SEC9fcb4c2c93ba76090739ea03b0b7d0ead884583aeb634c8dd65a48de1ede7e35"
DESKTOP_NOTIFY = True
# ===========================================

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "kanong_state.json")
LOG_FILE = os.path.join(HERE, "kanong.log")
SEEN_FILE = os.path.join(HERE, "seen_tids.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

# ============ 代理池 ============
PROXY_FILE = os.path.join(HERE, "proxies.txt")
_proxies = []
_proxy_idx = 0
_proxy_lock = threading.Lock()


def load_proxies():
    """加载代理列表"""
    global _proxies
    try:
        with open(PROXY_FILE, encoding="utf-8") as f:
            _proxies = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except Exception:
        _proxies = []
    return _proxies


# 代理健康度统计
_proxy_stats = {}   # {proxy: {"ok":n, "fail":n, "ms":平均耗时}}


def next_proxy():
    """按健康度取最优代理（成功率高、耗时的优先）"""
    global _proxy_idx
    with _proxy_lock:
        if not _proxies:
            return None
        # 排序：成功率高的优先，同成功率按耗时
        def score(p):
            st = _proxy_stats.get(p, {})
            ok = st.get("ok", 0)
            fail = st.get("fail", 0)
            ms = st.get("ms", 9999)
            total = ok + fail
            if total == 0:
                return (0, 0, 9999)   # 未测试的排中间
            rate = ok / total
            return (-rate, -ok, ms)
        ranked = sorted(_proxies, key=score)
        # 取前一半里轮换，避免总用同一个
        top = ranked[:max(3, len(ranked)//2)]
        p = top[_proxy_idx % len(top)]
        _proxy_idx += 1
        return p


def record_proxy(proxy, ok, ms=0):
    """记录代理使用结果"""
    if not proxy:
        return
    with _proxy_lock:
        st = _proxy_stats.setdefault(proxy, {"ok": 0, "fail": 0, "ms": 9999})
        if ok:
            st["ok"] += 1
            # 滑动平均耗时
            st["ms"] = (st["ms"] * 3 + ms) / 4 if st["ms"] < 9999 else ms
        else:
            st["fail"] += 1


def build_opener(proxy=None):
    """构建带代理的 opener"""
    cj = http.cookiejar.CookieJar()
    if proxy:
        ph = urllib.request.ProxyHandler({"http": "http://" + proxy,
                                          "https": "http://" + proxy})
        op = urllib.request.build_opener(ph, urllib.request.HTTPCookieProcessor(cj),
                                         urllib.request.HTTPSHandler(context=CTX))
    else:
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj),
                                         urllib.request.HTTPSHandler(context=CTX))
    op.addheaders = [
        ("User-Agent", UA),
        ("Accept", "text/html,application/xhtml+xml,*/*;q=0.8"),
        ("Accept-Language", "zh-CN,zh;q=0.9"),
        ("Cache-Control", "no-cache, no-store, must-revalidate"),
        ("Pragma", "no-cache"),
        ("Expires", "0"),
    ]
    return op


_cj = http.cookiejar.CookieJar()
_op = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(_cj),
    urllib.request.HTTPSHandler(context=CTX))
_op.addheaders = [
    ("User-Agent", UA),
    ("Accept", "text/html,application/xhtml+xml,*/*;q=0.8"),
    ("Accept-Language", "zh-CN,zh;q=0.9"),
    ("Cache-Control", "no-cache, no-store, must-revalidate"),
    ("Pragma", "no-cache"),
    ("Expires", "0"),
]


def log(msg):
    line = "[%s] %s" % (time.strftime("%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def fetch(url, tries=12):
    """抓页面：代理池轮换 + 直连兜底"""
    for i in range(tries):
        proxy = next_proxy()
        t_start = time.time()
        try:
            op = build_opener(proxy)
            r = op.open(url, timeout=4)
            h = r.read()
            _elapsed_ms = (time.time() - t_start) * 1000
            for enc in ("utf-8", "gb18030"):
                try:
                    t = h.decode(enc)
                    break
                except Exception:
                    t = h.decode("utf-8", "ignore")
            if len(t) > 5000:
                record_proxy(proxy, True, _elapsed_ms)
                if proxy and _elapsed_ms > 3000:
                    log("  ✓代理 %s 成功（%.1fs，偏慢）" % (proxy, _elapsed_ms/1000))
                return t
            log("  反爬页(代理%s)，重试 %d/%d" % (proxy or "直连", i + 1, tries))
            time.sleep(0.2)
        except Exception as e:
            record_proxy(proxy, False)
            err = repr(e)[:50]
            if "403" in err:
                log("  403(代理%s)，换下一个" % (proxy or "直连"))
            elif i < 2:
                log("  异常(代理%s): %s" % (proxy or "直连", err))
            time.sleep(0.1)
    # 最后兜底：直连
    try:
        op = build_opener(None)
        r = op.open(url, timeout=4)
        t = r.read().decode("utf-8", "ignore")
        if len(t) > 5000:
            log("  ✓直连成功")
            return t
    except Exception:
        pass
    return ""


def within_window(tstr, minutes=None):
    """判断发帖时间是否在最近 N 分钟内"""
    if minutes is None:
        minutes = WINDOW_MIN
    if not tstr:
        return False
    tstr = tstr.strip()
    now = time.time()
    try:
        if tstr in ("昨天",):
            return minutes >= 1440
        if tstr in ("前天",):
            return False
        m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?: (\d{1,2}):(\d{2}))?$", tstr)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            hh = int(m.group(4)) if m.group(4) else 0
            mi = int(m.group(5)) if m.group(5) else 0
            ts = time.mktime((y, mo, d, hh, mi, 0, 0, 0, -1))
            return (now - ts) <= minutes * 60
        if re.match(r"^\d{1,2}-\d{1,2}$", tstr):
            mm, dd = tstr.split("-")
            tm = time.localtime()
            ts = time.mktime((tm.tm_year, int(mm), int(dd), 0, 0, 0, 0, 0, -1))
            return (now - ts) <= minutes * 60 + 86400
        if re.match(r"^\d{1,2}:\d{2}$", tstr):
            hh, mi = tstr.split(":")
            tm = time.localtime()
            ts = time.mktime((tm.tm_year, tm.tm_mon, tm.tm_mday, int(hh), int(mi), 0, 0, 0, -1))
            if ts > now + 300:
                ts -= 86400
            return (now - ts) <= minutes * 60
    except Exception:
        return False
    return False


def parse_threads(html):
    """解析帖子列表，返回 [{tid,title,url}]

    卡农是 Discuz 改版，帖子链接形如：
        xyk-13108549-1.htm     （信用卡）
        yh-13108549-1.htm      （羊毛，同 tid 不同前缀）
    标题在 <a class="s xst">标题</a> 里
    """
    items = []
    # 主规则：class="s xst" 的链接就是帖子标题
    for m in re.finditer(
            r'<a\s+href="([a-z]{2,6}-(\d+)-\d+\.htm)"[^>]*class="[^"]*s xst[^"]*"[^>]*>'
            r'([^<]{2,120})',
            html):
        url, tid, title = m.group(1), m.group(2), m.group(3).strip()
        if not title or len(title) < 2:
            continue
        items.append({"tid": tid, "title": title, "url": BASE + "/" + url, "time": None})

    # 备用规则：任意 <a href="xxx-digits-1.htm"> 且有 title 属性
    if not items:
        for m in re.finditer(
                r'<a\s+href="([a-z]{2,6}-(\d+)-\d+\.htm)"[^>]*title="([^"]{4,120})"',
                html):
            url, tid, title = m.group(1), m.group(2), m.group(3).strip()
            items.append({"tid": tid, "title": title, "url": BASE + "/" + url, "time": None})

    # 补抓每帖的发帖时间
    # 卡农列表页结构：<span class="xi1"> 2026-11-18 10:34</span>
    for it in items:
        tid = it["tid"]
        # 从该帖的 tbody 块里找时间
        blk = re.search(r'normalthread_%s(.{0,4000}?)</tbody>' % tid, html, re.S)
        scope = blk.group(1) if blk else html
        m2 = re.search(r'<span class="xi1">\s*(\d{4}-\d{1,2}-\d{1,2} \d{1,2}:\d{2})', scope)
        if not m2:
            m2 = re.search(r'<span class="xi1">\s*(\d{1,2}-\d{1,2}|\d{1,2}:\d{2}|昨天|前天)', scope)
        if m2:
            it["time"] = m2.group(1).strip()
    # 去重
    seen, out = set(), []
    for it in items:
        if it["tid"] in seen:
            continue
        seen.add(it["tid"])
        out.append(it)
    return out


def board_titles(html):
    """从列表页抓所有可见标题（放宽，用于统计活跃度）"""
    titles = []
    for m in re.finditer(r'class="[^"]*(?:s xst|title|subject)[^"]*"[^>]*>([^<]{4,80})<', html):
        t = m.group(1).strip()
        if t and not t.isdigit():
            titles.append(t)
    return titles


# 主人指定不监控的银行（工农建光大，活动多为 VIP/代金券）
SKIP_BANKS = ["农行", "农业", "工行", "工商", "建行", "建设", "光大",
              "招商", "招行", "交通", "交行",
              "邮储", "华夏", "民生", "兴业"]

BANK_NAMES = ["浦发","中信","平安","广发","中行",
              "支付宝","微信","京东","抖音","美团","云闪付","中国银行"]

AMOUNT_RE = re.compile(r"(\d{1,5})\s*元")

def score_post(title, window_count, avg_count, kw_hits):
    """给单个帖子评分（基于羊毛专区线报特征）"""
    s = 0.0
    hit_words = []
    for kw, w in KEYWORDS.items():
        if kw in title:
            s += w
            hit_words.append(kw)
    # 跳过主人指定不看的银行（工农建光大，直接跳过）
    if any(b in title for b in SKIP_BANKS):
        return 0.0, []

    # 银行/机构名加成（39%线报含）
    for b in BANK_NAMES:
        if b in title:
            s += 3.5
            hit_words.append(b)
            break

    # 具体金额加成（23%线报含）
    # ===== 话费专项：命中即高分（主人特别关注）=====
    HUAFEI_STRONG = ["话费", "充话费", "话费券", "话费红包", "话费充值"]
    HUAFEI_WEAK = ["花费", "化费", "画费", "冲值", "充话", "三网"]
    if any(k in title for k in HUAFEI_STRONG):
        s += 6.0
        hit_words.append("话费★")
    if any(k in title for k in HUAFEI_WEAK):
        s += 4.0
        hit_words.append("话费谐音★")

    m = AMOUNT_RE.search(title)
    if m:
        amt = int(m.group(1))
        if amt >= 50:
            s += 2.5
        elif amt >= 20:
            s += 2.0
        elif amt >= 5:
            s += 1.5
        hit_words.append(f"{amt}元")
    # 活跃度加成
    if avg_count > 0:
        ratio = window_count / float(avg_count)
        if ratio >= 1.8:
            s += 1.5
        if ratio >= 2.5:
            s += 1.0
    # 多词共振
    if len(set(hit_words)) >= 2:
        s += len(set(hit_words)) - 1
    return s, hit_words



# ============ 单帖推送格式化 ============
HUAFEI_STRONG = ["话费", "充话费", "话费券", "话费红包", "话费充值"]
HUAFEI_WEAK = ["花费", "化费", "画费", "冲值", "充话"]
HF_DEAL_WORDS = ["出", "卖", "转", "甩", "让", "折", "T", "兑现"]
# 别人收话费的（不收这类推送）
HF_COLLECT_WORDS = ["收话费", "收话", "收一张", "有收", "谁收", "大量收", "求购", "收购"]


def _is_collect_hf(title):
    """判断是否为「收话费」类帖子：只要标题含"收"字就不推"""
    return "收" in title or "求购" in title or "收购" in title


def _fmt_single(title, url, score, is_hf):
    """格式化单帖推送正文：标题已做推送标题，正文只放链接"""
    return url


def notify(title, body):
    sent = []
    if DINGTALK_WEBHOOK:
        try:
            import hmac, hashlib, base64
            url = DINGTALK_WEBHOOK
            if DINGTALK_SECRET:
                ts = str(round(time.time() * 1000))
                sign_str = "%s\n%s" % (ts, DINGTALK_SECRET)
                hh = hmac.new(DINGTALK_SECRET.encode(), sign_str.encode(),
                              digestmod=hashlib.sha256).digest()
                sign = urllib.parse.quote_plus(base64.b64encode(hh))
                url += ("&" if "?" in url else "?") + "timestamp=%s&sign=%s" % (ts, sign)
            payload = json.dumps({
                "msgtype": "markdown",
                "markdown": {"title": title, "text": "### " + title + "\n\n" + body}}).encode()
            req = urllib.request.Request(url, data=payload,
                                         headers={"Content-Type": "application/json"})
            resp = urllib.request.urlopen(req, context=CTX, timeout=15).read().decode()
            if "errcode" in resp and '"errcode":0' in resp.replace(" ", ""):
                sent.append("钉钉")
            else:
                log("  钉钉返回: %s" % resp[:100])
        except Exception as e:
            log("  钉钉失败: %s" % repr(e)[:60])
    # 邮件仅作备用：钉钉没发成功时才发
    if not sent and MAIL_TO and MAIL_SMTP and MAIL_USER and MAIL_PASS:
        try:
            import smtplib
            from email.mime.text import MIMEText
            from email.header import Header
            msg = MIMEText(body, "plain", "utf-8")
            msg["Subject"] = Header(title, "utf-8")
            msg["From"] = MAIL_USER
            msg["To"] = MAIL_TO
            if MAIL_PORT == 465:
                srv = smtplib.SMTP_SSL(MAIL_SMTP, MAIL_PORT, timeout=20, context=CTX)
            else:
                srv = smtplib.SMTP(MAIL_SMTP, MAIL_PORT, timeout=20)
                srv.starttls(context=CTX)
            srv.login(MAIL_USER, MAIL_PASS)
            srv.sendmail(MAIL_USER, [x.strip() for x in MAIL_TO.split(",") if x.strip()],
                         msg.as_string())
            srv.quit()
            sent.append("邮件")
        except Exception as e:
            log("  邮件失败: %s" % repr(e)[:60])
    if DESKTOP_NOTIFY:
        try:
            from plyer import notification
            notification.notify(title=title, message=body[:200], timeout=15)
            sent.append("桌面")
        except Exception:
            pass
    log("  已推送: %s" % ("、".join(sent) if sent else "（无渠道）"))


PUSHED_FILE = os.path.join(HERE, "pushed_tids.json")


def load_seen():
    """已看过/已推送的帖子 ID（去重用）"""
    merged = set()
    for f in (SEEN_FILE, PUSHED_FILE):
        if os.path.exists(f):
            try:
                d = json.load(open(f, encoding="utf-8"))
                if isinstance(d, list):
                    merged.update(str(x) for x in d)
                elif isinstance(d, dict):
                    merged.update(str(k) for k in d.keys())
            except Exception:
                pass
    return merged


def save_seen(s):
    try:
        json.dump(list(s)[-5000:], open(SEEN_FILE, "w", encoding="utf-8"))
    except Exception:
        pass


def save_pushed(tids, titles=None):
    """单独记录已推送过的帖子（含时间），用于审计和永久去重"""
    d = {}
    if os.path.exists(PUSHED_FILE):
        try:
            d = json.load(open(PUSHED_FILE, encoding="utf-8"))
            if not isinstance(d, dict):
                d = {}
        except Exception:
            d = {}
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for t in tids:
        d[str(t)] = (titles or {}).get(t, now)
    # 只保留最近 2000 条
    if len(d) > 2000:
        items = sorted(d.items(), key=lambda x: x[1])[-2000:]
        d = dict(items)
    try:
        json.dump(d, open(PUSHED_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass


FAIL_FILE = os.path.join(HERE, "fail_count.json")


def _load_fail():
    try:
        return json.load(open(FAIL_FILE, encoding="utf-8"))
    except Exception:
        return {"count": 0, "lastAlert": 0}


def _save_fail(d):
    try:
        json.dump(d, open(FAIL_FILE, "w", encoding="utf-8"))
    except Exception:
        pass


def _on_fail(reason):
    """抓取失败时累计计数，连续 5 次才告警（约2.5分钟无数据）"""
    d = _load_fail()
    d["count"] = d.get("count", 0) + 1
    now = time.time()
    # 至少间隔 30 分钟才重复告警
    if d["count"] >= 5 and now - d.get("lastAlert", 0) > 1800:
        d["lastAlert"] = now
        _save_fail(d)
        notify("⚠ 卡农监控异常",
               "连续 %d 次抓取失败，可能被反爬拦截或网站结构已变。\n\n"
               "原因：%s\n\n请主人检查，或到服务器查看日志：\n"
               "/opt/monitor/kanong/run.log" % (d["count"], reason))
        d["count"] = 0
    _save_fail(d)


def _on_ok():
    d = _load_fail()
    if d.get("count", 0):
        d["count"] = 0
        _save_fail(d)


def check_once(seen, first_run=False):
    url = BASE + BOARD
    html = fetch(url)
    if not html:
        log("抓取失败")
        _on_fail("页面抓取为空")
        return False

    items = parse_threads(html)
    titles = board_titles(html)
    log("  板块帖子 %d 条（解析到链接 %d 个）" % (len(titles), len(items)))

    if not items and not titles:
        log("  没解析到内容，页面结构可能变了")
        _on_fail("页面解析不到帖子，网站结构可能已变")
        return False

    _on_ok()

    # 估算活跃度：本次可见帖子总数 vs 历史均值
    st = {}
    if os.path.exists(STATE_FILE):
        try:
            st = json.load(open(STATE_FILE, encoding="utf-8"))
        except Exception:
            st = {}
    hist = st.get("counts", [])
    avg = sum(hist) / float(len(hist)) if hist else 0

    new_items = [it for it in items if it["tid"] not in seen]

    # 按真实发帖时间做窗口过滤
    win_items = [it for it in items if within_window(it.get("time"))]
    if not win_items:
        win_items = new_items  # 时间抓不到就退回用新帖
    log("  板块 %d 条 | 窗口内(%d分) %d 条 | 新帖 %d 条 | 历史均值 %.0f"
        % (len(items), WINDOW_MIN, len(win_items), len(new_items), avg))

    # 评分：只评估尚未推送过的帖子，避免同一帖反复提醒
    win_count = len(win_items)
    fresh_items = [it for it in win_items if it["tid"] not in seen]
    hits = []
    for it in fresh_items:
        title = it["title"]
        if not items:
            _on_fail("解析到 0 条帖子，页面结构可能已变")
        # 话费帖优先：含话费词时不受排除规则限制
        is_huafei = any(k in title for k in ["话费","充话费","话费券","话费红包",
                                              "花费","化费","画费","冲值","充话"])
        if not is_huafei and any(x in title for x in EXCLUDE):
            continue
        s, words = score_post(title, win_count, avg, None)
        if s >= 2.0:
            hits.append((s, it, words))

    hits.sort(key=lambda x: -x[0])

    log("  综合分 %.1f（阈值 %.1f） 命中 %d 条"
        % (hits[0][0] if hits else 0.0, THRESHOLD, len(hits)))
    for s0, it0, w0 in hits[:5]:
        log("    %.1f分 [%s] %s" % (s0, ",".join(w0[:3]), it0["title"][:40]))

    # ============================================================
    # 单帖即时推送：每一条单独判断，单条单独发，不攒批
    # ============================================================
    pushed_any = False
    if not first_run:
        for s0, it0, w0 in hits:
            title = it0["title"]
            url = it0["url"]

            # --- 判断是否话费帖 ---
            is_hf = any(k in title for k in HUAFEI_STRONG + HUAFEI_WEAK)

            # --- 话费帖：必须含数字 + 出/收/谐音 ---
            if is_hf:
                # 别人收话费的，跟主人无关，直接跳过
                # 判断方式：话费前 8 个字内出现"收"，或含收类词组
                if _is_collect_hf(title):
                    log("  💰收话费帖，跳过：%s" % title[:36])
                    continue
                has_num = bool(re.search(r"\d", title))
                has_deal = any(k in title for k in HF_DEAL_WORDS)
                if not (has_num and has_deal):
                    log("  💰话费但不含数字+出收，跳过：%s" % title[:36])
                    continue
                notify(title[:40], _fmt_single(title, url, s0, True))
                log("  💰话费推送：%s" % title[:40])
                seen.add(it0["tid"]); save_seen(seen)
                save_pushed([it0["tid"]], {it0["tid"]: title[:40]})
                pushed_any = True
                continue

            # --- 普通帖：达到阈值才推 ---
            if s0 >= THRESHOLD:
                notify(title[:40], _fmt_single(title, url, s0, False))
                log("  ✓推送：%s" % title[:40])
                seen.add(it0["tid"]); save_seen(seen)
                save_pushed([it0["tid"]], {it0["tid"]: title[:40]})
                pushed_any = True

    if pushed_any:
        # 标记本批已处理，但不影响其它未达标的帖子下次判断
        for it in items:
            if it["tid"] not in seen:
                seen.add(it["tid"])
        save_seen(seen)
        hist.append(len(items))
        st["counts"] = hist[-50:]
        st["lastCheck"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            json.dump(st, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass
        return True

    for it in items:
        seen.add(it["tid"])
    save_seen(seen)

    # 更新活跃度历史
    hist.append(len(items))
    st["counts"] = hist[-50:]
    st["lastCheck"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        json.dump(st, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass
    return False


def main():
    once = len(sys.argv) > 1 and sys.argv[1] == "once"
    test = len(sys.argv) > 1 and sys.argv[1] == "test"

    if test:
        # 用已保存的页面自测解析
        p = os.path.join(HERE, "yh169.html")
        if not os.path.exists(p):
            print("没有测试页面，先跑一次 once")
            return
        h = open(p, encoding="utf-8", errors="ignore").read()
        items = parse_threads(h)
        print("解析到帖子 %d 条：" % len(items))
        for it in items[:10]:
            print("  [%s] %s" % (it["tid"], it["title"][:50]))
        return

    log("=" * 52)
    log("卡农放水信号监控启动")
    log("板块: %s%s" % (BASE, BOARD))
    log("间隔: %ds  阈值: %.1f" % (INTERVAL, THRESHOLD))
    log("=" * 52)

    seen = load_seen()
    if once:
        log("单次检查")
        check_once(seen, first_run=True)
        log("完成")
        return

    # 加载代理池
    px = load_proxies()
    if px:
        log("代理池: %d 个" % len(px))
    else:
        log("⚠ 无代理文件，走直连")

    log("首次检查建立基线…")
    check_once(seen, first_run=True)
    log("基线完成，开始循环")
    n = 0
    while True:
        try:
            time.sleep(INTERVAL)
            n += 1
            log("第 %d 次检查" % n)
            check_once(seen)
        except KeyboardInterrupt:
            log("已停止")
            break
        except Exception as e:
            log("异常: %s" % repr(e)[:100])
            time.sleep(30)


if __name__ == "__main__":
    main()
