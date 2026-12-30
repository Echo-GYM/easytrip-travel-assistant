"""对话主流程：记忆拼装 → Agent（API）或规则兜底 → 落库 → 返回前端。

规则兜底不是"假实现"：API 不可用（没配密钥/额度用尽/网络断）时，
用关键词解析意图 + 本地排程照样能出完整行程，保证答辩现场不会因为额度掉链子。
"""
from __future__ import annotations

import re
from datetime import date

from . import agent, db, llm, memory, rag, tools, weather
from .config import settings

CITY_ALIASES = {
    "南京": ["南京", "金陵"],
    "北京": ["北京", "首都"],
    "杭州": ["杭州", "西湖"],
    "成都": ["成都", "蓉城"],
    "西安": ["西安", "长安"],
    "石家庄": ["石家庄", "正定"],
}

TAG_KEYWORDS = {
    "历史": ["历史", "古迹", "古城", "文化", "博物馆"],
    "自然": ["自然", "风景", "山水", "公园", "湖"],
    "美食": ["美食", "吃", "小吃", "夜市"],
    "拍照": ["拍照", "出片", "打卡", "机位"],
    "夜游": ["夜游", "夜景", "晚上"],
    "博物馆": ["博物馆", "逛馆", "展览"],
    "亲子": ["亲子", "孩子", "小孩"],
    "爬山": ["爬山", "徒步", "登山"],
    "免费": ["免费", "省钱", "穷游", "预算少"],
    "文创": ["文创", "书店", "艺术"],
    "表演": ["演出", "表演", "千古情"],
}

_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}

# 用户常问但库里没有的城市：必须明确拒绝，不能悄悄拿别的城市顶替（之前"香港"被答成北京就是这坑）
UNSUPPORTED_CITIES = [
    # 直辖市与港澳台（北京/上海/重庆/天津 里只有北京支持，见文件末尾的剔除逻辑）
    "香港", "澳门", "台北", "高雄", "台中", "上海", "广州", "深圳", "重庆", "天津",
    # 河北 / 山西 / 内蒙
    "唐山", "保定", "邯郸", "廊坊", "沧州", "邢台", "衡水", "张家口", "承德", "秦皇岛",
    "太原", "大同", "临汾", "运城", "长治", "晋中", "阳泉", "忻州", "吕梁", "朔州", "晋城",
    "呼和浩特", "包头", "鄂尔多斯", "赤峰", "通辽", "呼伦贝尔", "乌兰察布", "巴彦淖尔", "乌海",
    # 东北
    "沈阳", "大连", "鞍山", "抚顺", "本溪", "丹东", "锦州", "营口", "盘锦", "葫芦岛",
    "长春", "吉林", "四平", "通化", "延吉", "松原", "白城",
    "哈尔滨", "齐齐哈尔", "大庆", "牡丹江", "佳木斯", "伊春", "黑河", "绥化",
    # 华东江浙沪
    "苏州", "无锡", "常州", "南通", "徐州", "扬州", "镇江", "泰州", "盐城", "淮安",
    "连云港", "宿迁", "江阴", "昆山",
    "宁波", "温州", "嘉兴", "绍兴", "金华", "台州", "湖州", "衢州", "丽水", "舟山", "义乌",
    # 安徽 / 福建 / 江西 / 山东
    "合肥", "芜湖", "蚌埠", "安庆", "马鞍山", "阜阳", "黄山", "滁州", "六安", "宣城",
    "福州", "厦门", "泉州", "漳州", "莆田", "三明", "南平", "龙岩", "宁德", "武夷山",
    "南昌", "九江", "赣州", "景德镇", "上饶", "宜春", "吉安", "抚州", "萍乡", "新余",
    "济南", "青岛", "烟台", "潍坊", "临沂", "淄博", "济宁", "泰安", "威海", "日照", "德州", "聊城", "滨州", "东营", "菏泽", "枣庄",
    # 华中
    "郑州", "洛阳", "开封", "南阳", "新乡", "许昌", "安阳", "商丘", "信阳", "周口", "驻马店",
    "平顶山", "焦作", "濮阳", "漯河", "三门峡", "鹤壁",
    "武汉", "宜昌", "襄阳", "荆州", "黄石", "十堰", "孝感", "荆门", "黄冈", "咸宁", "恩施",
    "长沙", "株洲", "湘潭", "衡阳", "岳阳", "常德", "郴州", "邵阳", "益阳", "永州", "怀化", "张家界",
    # 华南
    "珠海", "佛山", "东莞", "中山", "惠州", "汕头", "江门", "湛江", "茂名", "肇庆",
    "梅州", "汕尾", "河源", "阳江", "清远", "韶关", "潮州", "揭阳", "云浮",
    "南宁", "桂林", "柳州", "北海", "玉林", "梧州", "钦州", "贵港", "百色", "河池", "贺州", "防城港", "来宾", "崇左",
    "海口", "三亚", "儋州", "琼海", "文昌",
    # 西南
    "绵阳", "德阳", "宜宾", "泸州", "南充", "乐山", "自贡", "内江", "达州", "遂宁", "眉山", "广元", "雅安", "攀枝花", "西昌",
    "贵阳", "遵义", "六盘水", "安顺", "凯里", "都匀", "毕节", "铜仁",
    "昆明", "大理", "丽江", "曲靖", "玉溪", "保山", "昭通", "普洱", "临沧", "西双版纳", "香格里拉", "腾冲",
    "拉萨", "日喀则", "林芝", "昌都", "阿里",
    # 西北
    "咸阳", "宝鸡", "渭南", "延安", "榆林", "汉中", "安康", "商洛", "铜川",
    "兰州", "天水", "酒泉", "敦煌", "张掖", "武威", "平凉", "庆阳", "嘉峪关", "定西", "陇南",
    "西宁", "格尔木", "海东",
    "银川", "石嘴山", "吴忠", "固原", "中卫",
    "乌鲁木齐", "喀什", "伊宁", "克拉玛依", "吐鲁番", "哈密", "阿克苏", "库尔勒", "石河子", "阿勒泰",
    # 常被问到的境外
    "东京", "大阪", "京都", "北海道", "首尔", "济州", "曼谷", "清迈", "普吉", "新加坡", "巴厘岛", "吉隆坡",
    "巴黎", "伦敦", "纽约", "洛杉矶", "罗马", "米兰", "悉尼", "墨尔本", "迪拜", "莫斯科", "河内", "胡志明",
]
# 支持的城市不能被自己误伤（北京/南京/成都/杭州/石家庄/西安 不在上面，这里再兜一层）
UNSUPPORTED_CITIES = [c for c in dict.fromkeys(UNSUPPORTED_CITIES) if c not in tools.cities()]


def _parse_cn_date(text: str) -> str | None:
    """把「12.30号」「12月30日」「2027-01-05」「明天」解析成 ISO 日期，排程和天气都要用。"""
    from datetime import date, timedelta

    today = date.today()
    m = re.search(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return None
    m = re.search(r"(\d{1,2})\s*[月./]\s*(\d{1,2})\s*[日号]?", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            year = today.year
            try:
                candidate = date(year, month, day)
            except ValueError:
                return None
            # 行程规划默认面向未来：12 月说“1月4号”应是下一年，而不是刚过去的 1 月。
            # 只有明确写了年份（上面的完整年份分支）才允许保留过去日期。
            if candidate < today:
                candidate = date(year + 1, month, day)
            return candidate.isoformat()
    offset = {"今天": 0, "明天": 1, "后天": 2}.get(
        next((w for w in ("今天", "明天", "后天") if w in text), ""), None
    )
    if offset is not None:
        return (today + timedelta(days=offset)).isoformat()
    return None


def parse_intent(text: str, profile: dict | None = None, history_text: str = "") -> dict:
    profile = profile or {}
    city = ""
    for name, aliases in CITY_ALIASES.items():
        if any(alias in text for alias in aliases):
            city = name
            break
    # 不支持的城市要先判：否则会被历史/画像里的杭州、北京"接住"，答非所问
    # 注意"中山陵/北海公园"里的"中山/北海"是景点不是城市，命中景点名就跳过
    spot_names = [a["name"] for a in tools.load_attractions()]
    text_spot = tools.find_spot_in_text(text)
    unsupported = next(
        (c for c in UNSUPPORTED_CITIES if c in text and not any(c in nm for nm in spot_names)), ""
    )
    if not unsupported and not city and not text_spot:
        # 兜底识别"去XX/到XX"：既不是支持城市、也不是某个景点名，就当不支持。
        # “第一天去看兵马俑”里的“看兵马俑”不是城市，不能被这条正则误判。
        m = re.search(r"(?:去|到|飞)([\u4e00-\u9fa5]{2,4})", text)
        if m:
            cand = m.group(1)
            if not any(cand in nm for nm in spot_names) and not any(
                cand in al for al in (v for vs in CITY_ALIASES.values() for v in vs)
            ):
                unsupported = cand
    if unsupported and not city:
        return {
            "city": "", "days": 2, "daily_budget": None, "pace": "标准",
            "tags": [], "wants_plan": True, "unsupported": unsupported, "start": None,
            "people": 1, "budget_input": None, "budget_scope": "", "start_with": "", "end_with": "",
            "day_anchor_day": None, "day_anchor_name": "", "must_visit": "",
        }
    # 当前句里的景点反推城市优先于历史城市，避免旧会话中的南京/杭州抢走“看兵马俑”。
    if not city and text_spot:
        city = text_spot["city"]
    if not city and history_text:  # 多轮对话里用户常常只说"再加上…"，从上下文补城市
        for name, aliases in CITY_ALIASES.items():
            if any(alias in history_text for alias in aliases):
                city = name
                break
    if not city:
        city = profile.get("城市偏好", "")

    # 多轮里用户不会重复说天数和人数：从这句 → 上文 → 画像依次找
    # 先把"第一天/最后一天/第二天"这类序数词抠掉，否则会被当成"玩一天"
    day_text = re.sub(r"第[一二三四五六七]天|最后一天|倒数第?[一二三四五六七]天|头一天", "", text)
    days = None
    m = re.search(r"(\d+)\s*天", day_text)
    if m:
        days = int(m.group(1))
    else:
        m = re.search(r"([一二两三四五六七])\s*天", day_text)
        if m:
            days = _CN_NUM.get(m.group(1))
    if days is None:  # 继承：上文最近说的"3天" / 画像里的"N天"
        for src in (history_text, str(profile.get("预算", ""))):
            m = re.search(r"(\d+)\s*天", src or "")
            if m:
                days = int(m.group(1))
                break
    if days is None:
        days = 1 if re.search(r"一日游|当天|一天", day_text) else 2
    days = max(1, min(days, tools.MAX_DAYS))

    # 人数："2个人""两个人""我们俩"；"人均"不算（后面单独按人均处理）
    people = 1
    people_explicit = False
    m = re.search(r"(\d+)\s*个?\s*人", text)
    if m:
        people = int(m.group(1))
        people_explicit = True
    else:
        m = re.search(r"([一二两三四五六七八])\s*个?\s*人", text)
        if m:
            people = _CN_NUM.get(m.group(1), 1)
            people_explicit = True
        elif re.search(r"我们俩|我俩|俩人|两个大人", text):
            people = 2
            people_explicit = True
        elif re.search(r"一个人|独自一人|独自|单独出行|自己一个", text):
            people = 1
            people_explicit = True
    if not people_explicit:  # 当前句没说人数时，才继承上文或画像里的"N人同行"
        for src in (history_text, str(profile.get("同行人", "")), str(profile.get("预算", ""))):
            m = re.search(r"(\d+)\s*个?\s*人", src or "") or re.search(r"([一二两三四五六七八])\s*个?\s*人", src or "")
            if m:
                g = m.group(1)
                people = int(g) if g.isdigit() else _CN_NUM.get(g, 1)
                break
    people = max(1, min(people, 20))

    # 预算语义三种：全团总额（默认）/ 人均总额 / 人均单日；先记原值，最后折成人均日预算
    budget_input = None      # 用户原话里的数字
    budget_scope = ""        # total / per_person / per_day
    budget_explicit = False
    budget_patterns = (
        r"(?:预算|花费|大概|最多|总共|一共)[^\d]{0,4}(\d{2,6})",
        r"(\d{3,6})\s*(?:元|块)",
        # “成都1天300”省略“元/预算”时，天数后面的金额仍是预算；负向断言避免把“3天”的天数当金额。
        r"(?:\d+\s*天|[一二两三四五六七]\s*天|一日游|当天)[^\d]{0,4}(\d{2,6})(?!\s*天)",
        r"(\d{2,6})\s*(?:元|块)?[，,\s]*(?:一个人|每人|人均)",
    )
    m = None
    for pattern in budget_patterns:
        m = re.search(pattern, text)
        if m:
            break
    if m:
        budget_input = int(m.group(m.lastindex))
        budget_explicit = True
        if re.search(r"每天|每日", text):
            budget_scope = "per_day"
        elif re.search(r"人均|每人|一个人", text):
            budget_scope = "per_person"
        else:
            budget_scope = "total"

    daily_budget = None
    if budget_input:
        if budget_scope == "per_day":
            daily_budget = budget_input
        elif budget_scope == "per_person":
            daily_budget = max(40, budget_input // days)
        else:  # 全团总额 → 先除人数，再除天数
            daily_budget = max(40, budget_input // people // days)
    else:
        # 继承：这一句没说预算，就从上文最近一次、或长记忆画像里取，口径按"全团总额"理解
        src, scope = "", "total"
        m = re.search(r"预算[^\d]{0,4}(\d{2,6})", history_text or "")
        if m:
            src = m.group(1) or m.group(2)
            # 只有"人均 1800 元"这种明确写法才算人均，别被回复里的"人均日预算300"带跑
            scope = "per_person" if re.search(r"人均\s*\d{2,6}\s*元|每人\s*\d{2,6}\s*元", history_text or "") else "total"
        elif profile.get("预算"):
            raw = str(profile["预算"])
            m = re.search(r"(\d{2,6})", raw)
            src = m.group(1) if m else ""
            scope = "per_person" if re.search(r"人均|每人", raw) else "total"
        if src:
            budget_input = int(src)
            budget_scope = scope
            daily_budget = max(40, budget_input // (people if scope == "total" else 1) // days)

    # "第一天从天安门开始" / "先去故宫" / "第一站南锣鼓巷"
    start_with = ""
    for pat in (
        r"从([\u4e00-\u9fa5A-Za-z]{2,10}?)(?:开始|出发|起|玩起)",
        r"第一天[^\u4e00-\u9fa5]{0,2}(?:去|到|在|玩|安排)?([\u4e00-\u9fa5]{2,10})",
        r"(?:先去|先到|第一站|首站|头一站)[:：]?([\u4e00-\u9fa5A-Za-z]{2,10})",
    ):
        m = re.search(pat, text)
        if m:
            cand = m.group(1).strip()
            # "第一天去西湖" 会连动词一起吞进来，去掉前后缀再当景点名
            cand = re.sub(r"^(去|到|在|玩|安排|就|想|从)", "", cand)
            cand = re.sub(r"(开始|出发|玩起|起)$", "", cand)
            if len(cand) >= 2:
                start_with = cand
                break

    # "最后一天去西湖" / "结尾去博物院"：钉在最后一天
    end_with = ""
    m = re.search(r"(?:最后一天|末日|结尾|最后)[^\u4e00-\u9fa5]{0,2}(?:去|到|在|想|安排)?([\u4e00-\u9fa5]{2,10})", text)
    if m and re.search(r"最后一天|末日|结尾", text):
        cand = m.group(1).strip()
        end_with = re.sub(r"^(去|到|在|想|玩)", "", cand)
        if end_with and (end_with in start_with or start_with in end_with):
            start_with = ""

    # "第二天看升国旗"/"第3天去颐和园"：指定某一天的重点项（不只是第一天和最后一天）
    day_anchor_day = None
    day_anchor_name = ""
    m_day_anchor = re.search(
        r"第([一二三四五六七1-7])天[^\u4e00-\u9fa5]{0,2}"
        r"(?:去|到|在|想|要|看|玩|安排|打卡)?\s*"
        r"([\u4e00-\u9fa5A-Za-z]{2,12})",
        text,
    )
    if m_day_anchor and "最后一天" not in m_day_anchor.group(0):
        raw_day, cand = m_day_anchor.group(1), m_day_anchor.group(2).strip()
        day_anchor_day = int(raw_day) if raw_day.isdigit() else _CN_NUM.get(raw_day)
        cand = re.sub(r"^(去|到|在|想|要|看|玩|安排|打卡)+", "", cand)
        cand = re.sub(r"(开始|出发|玩起|起|吧|呢|啊)$", "", cand).strip()
        if day_anchor_day and len(cand) >= 2:
            day_anchor_name = cand
            # 第一天/最后一天复用已有锚点字段，保证旧的钉首站/尾站逻辑生效
            if day_anchor_day == 1 and not start_with:
                start_with = cand
            elif day_anchor_day == days and not end_with:
                end_with = cand

    # “想看兵马俑/一定要去兵马俑”：未指定第几天时作为必去项；预算不足也优先保留。
    must_visit = ""
    must_hit = tools.find_spot_in_text(text, city) if city else None
    if (
        must_hit
        and re.search(r"想|要|必去|必须|一定|打卡|参观|游览|逛|看|安排", text)
        and not re.search(r"不想|不要|不去|不看|别安排|去掉", text)
    ):
        must_visit = must_hit["name"]

    if re.search(r"轻松|不累|别太累|太累|慢|带老人|带孩子|休闲", text):
        pace = "轻松"
    elif re.search(r"特种兵|紧凑|尽量多|多玩", text):
        pace = "紧凑"
    else:
        pace = profile.get("节奏", "标准")

    tags = []
    for tag, words in TAG_KEYWORDS.items():
        if any(w in text for w in words):
            tags.append(tag)
    if "博物馆" in text and "历史" not in tags:
        tags.append("历史")

    wants_plan = bool(re.search(r"行程|路线|规划|安排|怎么玩|玩什么|攻略|计划|天", text))
    return {
        "city": city,
        "days": days,
        "daily_budget": daily_budget,
        "people": people,
        "people_explicit": people_explicit,
        "budget_input": budget_input,
        "budget_explicit": budget_explicit,
        "budget_scope": budget_scope,
        "start_with": start_with,
        "end_with": end_with,
        "day_anchor_day": day_anchor_day,
        "day_anchor_name": day_anchor_name,
        "must_visit": must_visit,
        "pace": pace,
        "tags": tags,
        "wants_plan": wants_plan,
        "start": _parse_cn_date(text),
        "unsupported": "",
    }


def _start_date(iso: str | None) -> date | None:
    if not iso:
        return None
    try:
        return date.fromisoformat(iso)
    except ValueError:
        return None


def _reply_from_plan(plan: dict) -> str:
    if not plan.get("ok"):
        return plan.get("error", "生成失败")
    t = plan["total"]
    people = int(t.get("people") or plan.get("people") or 1)
    head = f"{plan['city']} {plan['days']} 天 · 人均约 {t['per_person']} 元"
    if people > 1:
        head += f"，{people} 人合计约 {t['per_person'] * people} 元"
    lines = [head]
    if t["budget_total"]:
        bt = f"预算人均 {t['budget_total']} 元"
        if people > 1 and t.get("budget_input"):
            bt = f"预算 {people} 人合计 {t['budget_input']} 元 → 人均 {t['budget_total']} 元"
        lines.append(bt + ("，没超" if t["budget_ok"] else "，超了（建议减天或换免费景点）"))
    if plan.get("start_date"):
        first_weekday = ((plan.get("days_plan") or [{}])[0].get("weekday") or "")
        date_prefix = "出发日期" if not plan.get("start_date_assumed") else "默认出发日期"
        lines.append(f"{date_prefix}：{plan['start_date']} {first_weekday}".strip())
    if plan.get("date_note"):
        lines.append(plan["date_note"])
    if plan.get("start_with"):
        lines.append(f"第 1 天已按你的要求从「{plan['start_with']}」开始")
    if plan.get("end_with"):
        lines.append(f"最后一天已按你的要求安排「{plan['end_with']}」")
    if plan.get("day_anchor") and not plan.get("start_with") and not plan.get("end_with"):
        da = plan["day_anchor"]
        lines.append(f"第 {da['day']} 天已按你的要求把「{da['name']}」安排为当天首站")
    if plan.get("must_visit") and not (plan.get("start_with") or plan.get("end_with") or plan.get("day_anchor")):
        lines.append(f"已优先保留你明确想去的「{plan['must_visit']}」，预算紧张时也不会替换成免费景点")
    if plan.get("flag_note"):
        lines.append(plan["flag_note"])
    for d in plan["days_plan"]:
        spots = " → ".join(f"{i['time']} {i['name']}" for i in d["items"])
        lines.append(f"D{d['day']} {d['weekday']} {spots}")
    wx = plan.get("weather") or []
    if wx:
        lines.append(
            "天气：" + "；".join(
                f"D{w['day']} {w.get('text','')} {w.get('low','?')}~{w.get('high','?')}℃" for w in wx
            )
            + ("（接口实况）" if wx[0].get("source") == "api" else "（季节性常识）")
        )
    lines.append(f"门票{t['ticket']} + 餐{t['meal']} + 交通{t['transport']}")
    if plan["warnings"]:
        lines.append("提醒：" + "；".join(plan["warnings"][:2]))
    return "\n".join(lines)


def rule_reply(text: str, profile: dict, history: list[dict] | None = None, weather_list: list[dict] | None = None) -> dict:
    """没有 API 也能跑通：关键词解析 + 本地排程 / 本地 RAG。"""
    # 只取用户说过的话：助手的回复里带"人均 900 元"这类金额，会被误当成用户预算
    history_text = " ".join(m.get("content", "") for m in (history or [])[-8:] if m.get("role") == "user")
    intent = parse_intent(text, profile, history_text)
    city, days = intent["city"], intent["days"]

    if intent.get("unsupported"):
        return {
            "reply": (
                f"「{intent['unsupported']}」暂时没有景点数据，也查不了天气。现在能排的是："
                + "、".join(tools.cities())
                + "。换个城市我马上给你排 1~7 天。"
            ),
            "plan": None,
            "tips": [],
            "tools_used": ["parse_intent"],
            "profile": profile,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0, "model": "local-rule"},
            "mode": "rule",
            "degraded_reason": "该城市不在支持列表",
        }

    # "我刚才说了什么"——用来对照短记忆 / 持续记忆
    if re.search(r"刚才|刚刚|上一句|之前说|说了什么", text):
        last_user = next(
            (m.get("content", "") for m in reversed(history or []) if m.get("role") == "user"), ""
        )
        return {
            "reply": f"你刚才说的是：「{last_user}」。" if last_user else "这边没有上文了（短记忆是空的），你可能刚清空过记忆。",
            "plan": None,
            "tips": [],
            "tools_used": ["recall_short_memory"],
            "profile": profile,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0, "model": "local-rule"},
            "mode": "rule",
        }

    if not city:
        return {
            "reply": "想去哪个城市？目前支持：" + "、".join(tools.cities()) + "。说「南京两天 预算500」我就排。",
            "plan": None,
            "tips": [],
            "tools_used": ["parse_intent"],
            "profile": profile,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0, "model": "local-rule"},
            "mode": "rule",
            "degraded_reason": "未配置 LLM_API_KEY，已用本地规则模式",
        }

    if not tools.city_exists(city):
        return {
            "reply": f"暂时没有「{city}」的景点数据，目前支持：" + "、".join(tools.cities()) + "。",
            "plan": None,
            "tips": [],
            "tools_used": ["parse_intent"],
            "profile": profile,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0, "model": "local-rule"},
            "mode": "rule",
        }

    if intent["wants_plan"] or re.search(r"预算|规划|推荐|天气|下雨", text):
        wx = weather_list or weather.rule_forecast(city, _start_date(intent.get("start")), days)
        plan = tools.build_itinerary(
            city=city,
            days=days,
            daily_budget=None if intent.get("budget_input") else intent["daily_budget"],
            pace=intent["pace"],
            tags=intent["tags"],
            start=intent.get("start"),
            weather=wx,
            people=intent.get("people") or 1,
            start_with=intent.get("start_with") or None,
            end_with=intent.get("end_with") or None,
            day_anchor_day=intent.get("day_anchor_day"),
            day_anchor_name=intent.get("day_anchor_name") or None,
            must_visit=intent.get("must_visit") or None,
            total_budget=intent.get("budget_input") if intent.get("budget_scope") in ("total", "") else None,
            per_person_budget=intent.get("budget_input") if intent.get("budget_scope") == "per_person" else None,
        )
        reply = _reply_from_plan(plan)
        return {
            "reply": reply,
            "plan": plan,
            "tips": [],
            "tools_used": ["parse_intent", "build_itinerary", "weather"],
            "profile": profile,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0, "model": "local-rule"},
            "mode": "rule",
        }

    hits = rag.retrieve(f"{city} {text}", k=6)
    local_hits = [h for h in hits if city in h["text"] or city in h["source"]]
    hits = (local_hits or hits)[:3]
    if hits:
        reply = "查到这些贴士：\n" + "\n".join(f"· {h['text']}" for h in hits[:3])
    else:
        reply = "知识库里没查到，换个说法再问我，比如「南京周一哪些馆闭馆」。"
    return {
        "reply": reply,
        "plan": None,
        "tips": hits,
        "tools_used": ["parse_intent", "get_travel_tips"],
        "profile": profile,
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0, "model": "local-rule"},
        "mode": "rule",
    }


async def handle_chat(
    message: str,
    thread_id: str,
    user_id: str,
    memory_mode: str = "persist",
) -> dict:
    profile = db.get_profiles(user_id)
    history = (
        [{"role": m["role"], "content": m["content"]} for m in db.get_messages(
            thread_id, limit=settings.short_memory_turns * 2, user_id=user_id
        )]
        if memory_mode == "persist"
        else memory.get(thread_id)
    )

    degraded_reason = None
    result = None
    # 不支持的城市：本地直接答，别浪费一次大模型调用（也避免模型顺着历史把北京/杭州当答案）
    _hist = " ".join(m.get("content", "") for m in history[-8:] if m.get("role") == "user")
    intent = parse_intent(message, profile, _hist)
    if intent.get("unsupported"):
        result = rule_reply(message, profile, history)
    elif settings.api_ready:
        try:
            result = await agent.run(message, history, profile, user_id)
        except llm.LLMUnavailable as exc:
            degraded_reason = str(exc)

    if result is None:
        # 规则模式也带天气：先异步取一次（无 AppCode 时是本地季节常识，不联网）
        wx = None
        if intent.get("city") and tools.city_exists(intent["city"]):
            wx = await weather.forecast(
                intent["city"], _start_date(intent.get("start")), intent.get("days") or 2
            )
        result = rule_reply(message, profile, history, weather_list=wx)
        degraded_reason = degraded_reason or result.get("degraded_reason")
        result["degraded_reason"] = degraded_reason

    # 确定性兜底：用户原话里的人数/预算/第一站优先级高于模型传参，不一致就用同一套本地规则重排，
    # 只重排、不再多调一次模型（省钱），并把回复换成与真实排程逐字一致的文字。
    plan = result.get("plan")
    if plan and plan.get("ok"):
        it = intent
        t = plan.get("total") or {}
        people_now = int(t.get("people") or plan.get("people") or 1)
        want_people = int(it.get("people") or 1)
        budget_bad = False
        if it.get("budget_input"):
            if it.get("budget_scope") == "per_person":
                budget_bad = t.get("budget_total") != it["budget_input"]
            elif it.get("budget_scope") == "total":
                budget_bad = t.get("budget_input") != it["budget_input"]
        start_bad = bool(it.get("start_with")) and not plan.get("start_with")
        end_bad = bool(it.get("end_with")) and not plan.get("end_with")
        date_bad = bool(it.get("start")) and plan.get("start_date") != it["start"]
        day_bad = False
        if it.get("day_anchor_name") and it.get("day_anchor_day"):
            want_day = min(int(it["day_anchor_day"]), int(plan.get("days") or 1))
            got_anchor = plan.get("day_anchor") or {}
            day_bad = got_anchor.get("day") != want_day
        must_bad = bool(it.get("must_visit")) and it["must_visit"] not in (plan.get("spots") or [])
        if want_people != people_now or budget_bad or start_bad or end_bad or date_bad or day_bad or must_bad:
            rebuild_start = it.get("start") or plan.get("start_date")
            wx = await weather.forecast(plan["city"], _start_date(rebuild_start), plan["days"])
            fresh = tools.build_itinerary(
                city=plan["city"],
                days=plan["days"],
                daily_budget=None,
                pace=plan.get("pace") or "标准",
                tags=plan.get("tags") or [],
                start=rebuild_start,
                weather=wx,
                people=want_people,
                start_with=it.get("start_with") or None,
                end_with=it.get("end_with") or None,
                day_anchor_day=it.get("day_anchor_day"),
                day_anchor_name=it.get("day_anchor_name") or None,
                must_visit=it.get("must_visit") or None,
                total_budget=it.get("budget_input") if it.get("budget_scope") in ("total", "") else None,
                per_person_budget=it.get("budget_input") if it.get("budget_scope") == "per_person" else None,
            )
            if fresh.get("ok"):
                result["plan"] = fresh
                result["reply"] = _reply_from_plan(fresh)
                result["tools_used"] = list(result.get("tools_used") or []) + ["build_itinerary(recheck)"]

    # 回复里写的"人均 X 元"必须和真实排程对得上：模型偶尔会把预算当成人均花费，差太多就用本地模板重写
    final_plan = result.get("plan")
    if result.get("mode") == "api" and final_plan and final_plan.get("ok"):
        real = int(final_plan["total"]["per_person"])
        said = [int(n) for n in re.findall(r"人均\D{0,6}(\d{2,6})\s*元", result.get("reply") or "")]
        if any(abs(n - real) > max(30, real * 0.15) for n in said):
            result["reply"] = _reply_from_plan(final_plan)
            result["tools_used"] = list(result.get("tools_used") or []) + ["reply_guard"]

    # 长记忆兜底抽取：规则能识别的稳定偏好直接入库（已有则保留旧值，避免频繁覆盖）
    for key, value in memory.extract_preferences(message).items():
        if key not in db.get_profiles(user_id):
            db.upsert_profile(user_id, key, value, source="rule")

    # 但用户本轮明确纠正人数/预算时，要用新值覆盖旧画像，不能让“一个人”继续继承成 2 人。
    if intent.get("people_explicit"):
        db.upsert_profile(user_id, "同行人", f"{intent['people']}人", source="rule")
    if intent.get("budget_explicit") and intent.get("budget_input"):
        budget_value = int(intent["budget_input"])
        if intent.get("budget_scope") == "per_person":
            profile_budget = f"人均{budget_value}元"
        elif intent.get("budget_scope") == "per_day":
            profile_budget = f"每天{budget_value}元"
        else:
            profile_budget = f"{budget_value}元 {intent['people']}人"
        db.upsert_profile(user_id, "预算", profile_budget, source="rule")

    result["profile"] = db.get_profiles(user_id)

    db.add_message(thread_id, user_id, "user", message, result["mode"])
    db.add_message(thread_id, user_id, "assistant", result["reply"], result["mode"])
    memory.push(thread_id, "user", message)
    memory.push(thread_id, "assistant", result["reply"])
    if result.get("plan") and result["plan"].get("ok"):
        db.save_plan(thread_id, user_id, result["plan"])

    result["usage_summary"] = db.usage_summary(user_id)
    result["memory"] = {
        "mode": memory_mode,
        "short_messages": len(memory.get(thread_id)),
        "history_hosted": len(history),
    }
    return result

