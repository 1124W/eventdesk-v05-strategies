"""Conservative BTC news hypotheses, not estimates of expected return."""
import re
import unicodedata
from dataclasses import dataclass


VERSION = "official-btc-news-v1"


@dataclass(frozen=True)
class Assessment:
    direction: str
    material: bool
    family: str
    reason: str
    exercise: bool = False


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).lower().replace("’", "'").split())


BTC = re.compile(r"\b(?:bitcoin|btc|xbt)\b")
NON_BTC = re.compile(r"\b(?:bitcoin cash|bitcoin sv|wrapped bitcoin|bitcoin futures|leveraged|inverse)\b")
EXERCISE = re.compile(r"\b(?:tabletop|simulation|simulated|drill|mock exercise|test announcement|for testing only|exercise scenario)\b")
UNCERTAIN = re.compile(
    r"\b(?:no|not|never|denies? reports?|didn't|hasn't|hadn't|won't|isn't|wasn't|without|"
    r"propos\w*|consider\w*|could|may|might|rumou?r\w*|would|plans? to|seeks?|intends?|"
    r"if|pending|recommend\w*|alleg\w*|speculat\w*|unconfirmed|draft|comment period|"
    r"scheduled|investigating|anniversary|retrospect\w*|recap|revisits?|previously|last year|"
    r"misleading|unauthorized|fake|false|corrects?|correction|clarif\w*|withdraws? the claim)\b")
FUND = re.compile(r"\b(?:etfs?|etps?|exchange[ -]traded (?:funds?|products?))\b")
ADDS = re.compile(r"\b(?:approves?|approved|grants? approval|authorizes?|authorized|permits?|permitted)\b")
STOPS = re.compile(r"\b(?:bans?|banned|halts?|halted|suspends?|suspended|prohibits?|prohibited|revokes?|revoked)\b")
PURCHASE = re.compile(r"\b(?:purchased|has purchased|bought|completed (?:the |a )?(?:acquisition|purchase))\b")
SALE = re.compile(r"\b(?:sold|has sold|completed (?:the |a )?sale)\b")
OFFICIAL = re.compile(r"\b(?:u\.?s\.? (?:treasury|government)|united states (?:treasury|government)|treasury department)\b")
AMOUNT = re.compile(r"(?<![\w$.,])([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{3,})(?:\.0+)?\s+(?:btc|bitcoin(?:s)?)\b")
FED_GUARD = re.compile(r"\b(?:expected|expectations?|anticipat\w*|forecast\w*|scheduled meeting|regular meeting|"
                       r"meeting minutes|minutes of|minutes from|prior|earlier|in retrospect|reviews?|opposed?|"
                       r"against|declin\w*|unchanged|hypothetical|recount\w*|anniversar\w*)\b")
FED_DECISION = re.compile(
    r"\b(?:federal reserve(?: board)?|federal open market committee|fomc|the committee) "
    r"(?:(?:has |today )?(?:decided|voted|agreed) to |has |today )?"
    r"(raises?|raised|hikes?|hiked|increases?|increased|lowers?|lowered|cuts?|reduces?|reduced) "
    r"(?:the |its )?(?:target range for (?:the )?)?federal funds (?:target )?rate(?: target range)? "
    r"by (\d+(?:\.\d+)?)\s*[- ]?(basis points?|bps|percentage points?)\b")

CHINESE_MEDIA = {"jin10","toutiao","chinanews"}
TECH_NAMES = re.compile(r"黄仁勋|英伟达|nvidia|jensen huang|jen-hsun huang", re.I)
CN_QUALIFIER = re.compile(r"或将|或已|尚未|不会|不予|不排除|未曾|并未|拟|考虑|预计|计划|传闻|据传|否认|辟谣|澄清|回顾|若|假设|期权|期货|杠杆|反向|并非|不实|误传|取消|演练|测试|模拟|[?？]")


def topic_for(source_id,title,family):
    if source_id in ("nvidia_cn","nvidia") or TECH_NAMES.search(title):
        return "科技与人物"
    if (family or "").startswith("us-fed-") or re.search(r"美联储|联邦基金利率|federal funds|fomc",title,re.I):
        return "宏观政策"
    if family or re.search(r"比特币|\b(?:btc|bitcoin)\b",title,re.I):
        return "BTC 政策" if family else "BTC 市场"
    return "平台运行" if source_id=="coinbase" else "市场资讯"


HK_TEXT = str.maketrans({"歡":"欢","幣":"币","貨":"货","現":"现","證":"证","監":"监","會":"会","暫":"暂",
                        "買":"买","賣":"卖","權":"权","槓":"杠","桿":"杆","預":"预","計":"计","擬":"拟",
                        "傳":"传","聞":"闻","認":"认","謠":"谣","闢":"辟","顧":"顾","劃":"划","亞":"亚",
                        "並":"并","實":"实","誤":"误","將":"将","慮":"虑","據":"据","設":"设","練":"练",
                        "測":"测","試":"试","即":"即","時":"时","佈":"布"})
HK_PRODUCT = r"(?:比特币现货|现货比特币|btc现货|现货btc)(?:etf|交易所买卖基金)"
HK_OPEN = re.compile(r"(?:香港交易所|港交所)(?:宣布|欢迎|批准)(?:香港|亚洲)?首批"+HK_PRODUCT+r"(?:正式)?上市[。.!！]?")
HK_STOP = re.compile(r"(?:香港交易所|港交所)(?:宣布)?(?:即日|即时|立即)?(?:暂停|停止|中止|禁止)(?:所有|全部|全港)(?:在港上市的)?"+HK_PRODUCT+r"(?:的)?(?:交易|买卖)[。.!！]?")


def chinese_assessment(source_id, head, excerpt):
    if TECH_NAMES.search(head) or source_id in ("nvidia_cn","nvidia"):
        family = ""
        if re.search(r"nvidia board (?:reinstates|reappoints) jensen huang as [^.!?]{0,45}(?:ceo|chief executive)",head
                     ) or re.search(r"(?:nvidia|英伟达)\s*董事会(?:恢复|重新任命)黄仁勋[^。！？]{0,30}(?:首席执行官|ceo)",head):
            family = "nvidia-leadership-jensen-reinstatement"
        if CN_QUALIFIER.search(head) or UNCERTAIN.search(head) or "?" in head:
            family = ""
        return Assessment("",False,family,"科技人物或公司消息可能影响风险偏好，BTC 的 30 分钟方向待验证")
    if CN_QUALIFIER.search((head+" "+excerpt).translate(HK_TEXT)):
        return Assessment("",False,"","报道含预期、否认、回顾或衍生品语境，方向待确认")
    compact = re.sub(r"\s+","",head.translate(HK_TEXT))
    opened, stopped = HK_OPEN.fullmatch(compact), HK_STOP.fullmatch(compact)
    if opened or stopped:
        official = source_id=="hkex_cn"
        family = "hk-spot-btc-fund-market-"+("open" if opened else "stop")
        why = "首批现货 BTC ETF 上市" if opened else "所有现货 BTC ETF 暂停交易"
        return Assessment("up" if opened else "down",official,family,
                          ("港交所正式披露"+why+"，按市场准入变化判断" if official else
                           "媒体报道港交所"+why+"，等待交易所原文核对"))
    if source_id=="hkex_cn":
        return Assessment("",False,"","公告未明确变更香港全市场现货 BTC ETF 的交易准入")
    # A media report may annotate a policy family without claiming its execution key.
    match = re.search(r"(?:美国证交会|美国证券交易委员会|美国证监会|美国sec|\bsec)[：:\s]*(?:已|正式)?"
                      r"(批准|暂停|禁止)(?:了)?(?:多只|多支|所有|全部|多家)(?:比特币现货|现货比特币|现货btc)\s*"
                      r"etf(?:的)?(?:上市|交易|上市交易)?(?:[。！.!]|$)",head)
    if match:
        up = match[1]=="批准"
        return Assessment("up" if up else "down",False,"us-spot-btc-fund-market-"+("open" if up else "stop"),
                          "媒体报道美国现货 BTC ETF 市场准入有变，等待监管原文核对")
    return Assessment("",False,"","财经媒体线索，尚无可判定 BTC 方向的已确认事件")


def assess(source_id, title, summary=""):
    head, excerpt = normalize(title), normalize(summary)[:450]
    unknown = lambda reason: Assessment("", False, "", reason)
    if EXERCISE.search(head) or EXERCISE.search(excerpt):
        return Assessment("", False, "", "演练或测试内容", True)
    if source_id in CHINESE_MEDIA or source_id in ("nvidia_cn","nvidia","hkex_cn"):
        return chinese_assessment(source_id,head,excerpt)
    if source_id == "fed":
        # Only use the release body when the headline explicitly identifies a policy statement.
        policy_head = re.search(r"\b(?:fomc statement|monetary policy|federal funds rate|unscheduled meeting|emergency meeting)\b",head)
        policy = (head + ". " + excerpt) if policy_head else head
        emergency = re.search(r"\b(?:unscheduled|emergency) (?:policy |fomc )?(?:meeting|decision|rate (?:cut|hike))\b",policy)
        matches = list(FED_DECISION.finditer(policy))
        if emergency and len(matches)==1 and not (UNCERTAIN.search(policy) or FED_GUARD.search(policy) or "?" in policy):
            action, size, unit = matches[0].groups()
            bps = float(size) * (100 if "percentage" in unit else 1)
            if 50 <= bps <= 500:
                cuts = action.startswith(("lower", "cut", "reduc"))
                return Assessment("up" if cuts else "down", True, "us-fed-emergency-" + ("cut" if cuts else "hike"),
                                  f"美联储明确披露临时决议及{bps:g}个基点的" + ("降息；按流动性宽松假设" if cuts else "加息；按流动性收紧假设"))
    if not BTC.search(head):
        return unknown("标题未明确涉及 BTC")
    if NON_BTC.search(head):
        return unknown("涉及其他资产或衍生品，不能外推到 BTC 现货")
    # A definitive headline is necessary. Qualifiers in the lead can retract it.
    # In a final SEC order, "proposed rule changes" describes the object already approved.
    # Narrow this exception to the multi-exchange, spot Bitcoin trust listing order.
    final_trust_order = source_id == "sec" and all(exchange in head for exchange in ("nyse arca", "nasdaq", "cboe")) and re.search(
        r"; order granting (?:accelerated )?approval of proposed rule changes\b[^;]{0,160} "
        r"to list and trade bitcoin-based commodity-based trust shares(?: and trust units)?[.]?$", head)
    qualifications = head.replace("proposed rule changes", "rule changes") if final_trust_order else head
    if UNCERTAIN.search(qualifications) or re.search(
            r"\b(?:not (?:approved|authorized|true|correct|completed)|did not|has not|"
            r"false (?:report|statement)|unauthorized (?:post|message)|only a proposal)\b", excerpt):
        return unknown("有否定、提案、回顾或未确认表述")
    if final_trust_order:
        return Assessment("up", True, "us-spot-btc-fund-market-open", "SEC 正式批准三家交易所上市交易 BTC 信托份额")
    # Avoid joining assets and verbs from independent clauses or two different decisions.
    if any(x in head for x in (";", " but ", " however ", " while ", "?")):
        return unknown("多重或疑问语境，方向不明确")
    if source_id in ("sec", "whitehouse", "fed", "doj"):
        # Require fund-market access itself to be the object, not litigation, fees, or options.
        generic = re.search(r"\bspot (?:bitcoin|btc) (?:etfs|etps|exchange[ -]traded (?:funds|products))\b", head)
        regulator = re.search(r"\b(?:sec|securities and exchange commission)\b",head)
        if generic and (source_id == "sec" or regulator):
            subject = head[:generic.start()]
            tail = head[generic.end():].strip(" .:")
            before = re.search(r"\b(approves?|approved|authorizes?|authorized|permits?|permitted|"
                               r"bans?|banned|halts?|halted|suspends?|suspended|prohibits?|prohibited|revokes?|revoked) "
                               r"(?:(?:the |all |u\.s\. )?(?:listing|trading|listing and trading) (?:and trading )?(?:of|in) )?"
                               r"(?:all |multiple |u\.s\. )?$", subject)
            after = re.fullmatch(r"(?:are |were |have been )?(approved|authorized|permitted|banned|halted|"
                                 r"suspended|prohibited|revoked)(?: (?:by (?:the )?sec|in the united states))?",tail)
            # Do not interpret "approves spot Bitcoin ETFs' options..." as ETF approval.
            if before and tail not in ("", "in the united states", "for listing and trading", "for trading"):
                before = None
            action = before.group(1) if before else after.group(1) if after else ""
            if ADDS.fullmatch(action):
                return Assessment("up", True, "us-spot-btc-fund-market-open", "美国监管机构明确批准多只现货 BTC 产品上市或交易")
            if STOPS.fullmatch(action):
                return Assessment("down", True, "us-spot-btc-fund-market-stop", "美国监管机构明确暂停或禁止现货 BTC 产品交易")
        if source_id in ("whitehouse", "doj") and OFFICIAL.search(head):
            actor = OFFICIAL.search(head)
            amount = AMOUNT.search(head, actor.end())
            if amount and int(amount.group(1).replace(",", "")) >= 10_000:
                # Only amounts directly governed by the government's completed buy/sell verb count.
                action = head[actor.end():amount.start()].strip()
                if PURCHASE.fullmatch(action) or SALE.fullmatch(action):
                    buy = bool(PURCHASE.fullmatch(action))
                    return Assessment("up" if buy else "down", True, "us-gov-btc-" + ("purchase" if buy else "sale"),
                                      "美国政府披露已完成至少一万枚 BTC 的购买" if buy else "美国政府披露已完成至少一万枚 BTC 的出售")
    if source_id == "coinbase" and re.search(r"\b(?:outage|disruption|delayed sends|delayed withdrawals)\b",head):
        return Assessment("down", False, "", "单一平台服务受阻，未确认影响 BTC 全市场")
    return unknown("未命中已确认且影响范围明确的重大 BTC 事件")
