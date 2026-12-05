# -*- coding: utf-8 -*-
"""
美股ETF速览 数据抓取
数据源：
  - 腾讯行情 qt.gtimg.cn       → 场内现价、成交额
  - 天天基金 fundmobapi         → 规模、单位净值、近1年涨跌、管理费/托管费、场外联接基金申购限额
  - 跟踪误差：来自基金最新定期报告，静态配置（低频，人工季度核查）
溢价率 = (场内现价 - 单位净值) / 单位净值 × 100%
年费率 = 管理费 + 托管费
"""
import json, os, time, datetime, urllib.request, urllib.error

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TZ8 = datetime.timezone(datetime.timedelta(hours=8))

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36'
UA_M = 'Mozilla/5.0 (Linux; Android 10;Pixel) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36'

# ─────────────────────────── 基金配置 ───────────────────────────
# (代码, 简称, 公司, 分组, 场外联接代码 or None, 年化跟踪误差%)
FUNDS = [
    # 纳指100 (12)
    ('159941', '广发',   '广发',     'ndx',  '270042', 1.01),
    ('513100', '国泰',   '国泰',     'ndx',  '160213', 0.99),
    ('513300', '华夏',   '华夏',     'ndx',  '015299', 2.17),
    ('159501', '嘉实',   '嘉实',     'ndx',  '016532', 1.00),
    ('159632', '华安',   '华安',     'ndx',  '040046', 1.03),
    ('159659', '招商',   '招商',     'ndx',  '019547', 1.06),
    ('159513', '大成',   '大成',     'ndx',  '000834', 1.01),
    ('513110', '华泰',   '华泰柏瑞', 'ndx',  '019524', 1.02),
    ('159696', '易方达', '易方达',   'ndx',  '161130', 0.99),
    ('159660', '汇添富', '汇添富',   'ndx',  '018966', 1.02),
    ('513390', '博时',   '博时',     'ndx',  '016055', 1.05),
    ('513870', '富国',   '富国',     'ndx',  None,     0.98),
    # 标普500 (4)
    ('513500', '博时',   '博时',     'spx',  '018738', 1.08),
    ('513650', '南方',   '南方',     'spx',  None,     1.03),
    ('159655', '华夏',   '华夏',     'spx',  '018064', 2.15),
    ('159612', '国泰',   '国泰',     'spx',  '017028', 1.01),
    # 纳指科技 (1)
    ('159509', '景顺',   '景顺长城', 'ndxt', '017091', 1.34),
]

GROUP_NAME = {'ndx': '纳指100', 'spx': '标普500', 'ndxt': '纳指科技'}

# 每组的提示语（根据当日数据动态生成，此处为模板）
GROUP_TIP = {
    'ndx':  '参考溢价均处于高位',
    'spx':  '参考溢价相对温和',
    'ndxt': '参考溢价显著偏高',
}


def get(url, headers=None, timeout=15, encoding=None):
    h = {'User-Agent': UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        if encoding:
            return raw.decode(encoding, 'ignore')
        return raw.decode('utf-8', 'ignore')
    except Exception as e:
        print(f'  [warn] 请求失败 {url[:60]} {e}', flush=True)
        return None


def pref(c):
    return ('sh' if c.startswith('5') else 'sz') + c


def fetch_quotes(codes):
    """腾讯行情：现价、成交额（万元）"""
    url = 'https://qt.gtimg.cn/q=' + ','.join(pref(c) for c in codes)
    txt = get(url, timeout=15, encoding='gbk')
    out = {}
    if not txt:
        return out
    for line in txt.strip().split('\n'):
        if '="' not in line:
            continue
        f = line.split('="')[1].rstrip('";').split('~')
        if len(f) < 38:
            continue
        try:
            out[f[2]] = {
                'price': float(f[3]),
                'amount_wan': float(f[37]),  # 成交额（万元）
                'chg': float(f[32]) if f[32] else 0,  # 当日涨跌%
            }
        except (ValueError, IndexError):
            continue
    return out


def fetch_y1_price(code):
    """近1年场内价格涨幅（不复权，与截图口径一致）"""
    sym = pref(code)
    url = f'https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={sym},day,,,300'
    txt = get(url, timeout=15)
    if not txt:
        return None
    try:
        kl = json.loads(txt)['data'][sym].get('day') or []
        if len(kl) < 2:
            return None
        # 基准：1年前最后一个交易日（约250交易日前，用日期精确匹配）
        today = datetime.date.today()
        try:
            yday = today.replace(year=today.year - 1)
        except ValueError:  # 2月29日
            yday = today.replace(year=today.year - 1, day=28)
        ystr = yday.isoformat()
        base_candidates = [k for k in kl if k[0] <= ystr]
        base = base_candidates[-1] if base_candidates else kl[0]
        last = kl[-1]
        return round((float(last[2]) / float(base[2]) - 1) * 100, 2)
    except Exception as e:
        print(f'  [warn] {code} 1年涨幅计算失败 {e}', flush=True)
        return None


def fetch_ttjj(code):
    """天天基金：规模、净值、近1年涨跌、费率"""
    hm = {'User-Agent': UA_M}
    basic = None
    detail = None
    for attempt in range(2):
        u1 = f'https://fundmobapi.eastmoney.com/FundMNewApi/FundMNBasicInformation?FCODE={code}&deviceid=1&plat=Android&product=EFund&version=6.2.8'
        u2 = f'https://fundmobapi.eastmoney.com/FundMNewApi/FundMNDetailInformation?FCODE={code}&deviceid=1&plat=Android&product=EFund&version=6.2.8'
        try:
            basic = json.loads(get(u1, hm, 12) or '{}').get('Datas')
            detail = json.loads(get(u2, hm, 12) or '{}').get('Datas')
            if basic:
                break
        except Exception:
            pass
        time.sleep(0.5)
    basic = basic or {}
    detail = detail or {}
    def fnum(v, default=None):
        try:
            return float(v)
        except (TypeError, ValueError):
            return default
    mgmt = fnum((detail.get('MGREXP') or '').rstrip('%'))
    trust = fnum((detail.get('TRUSTEXP') or '').rstrip('%'))
    fee = round(mgmt + trust, 2) if mgmt is not None and trust is not None else None
    return {
        'scale': round(fnum(basic.get('ENDNAV'), 0) / 1e8, 2),  # 亿元
        'nav': fnum(basic.get('DWJZ')),
        'nav_date': basic.get('FSRQ'),
        'y1': fnum(basic.get('SYL_1N')),  # 近1年净值涨跌%
        'fee': fee,
        'mgmt': mgmt,
        'trust': trust,
        'buy': basic.get('BUY'),
    }


def fetch_limit(link_code):
    """场外联接基金申购限额：状态 + 单日上限"""
    if not link_code:
        return {'status': '无场外联接', 'limit': None, 'link': None, 'link_name': None}
    hm = {'User-Agent': UA_M}
    u = f'https://fundmobapi.eastmoney.com/FundMNewApi/FundMNBasicInformation?FCODE={link_code}&deviceid=1&plat=Android&product=EFund&version=6.2.8'
    try:
        d = json.loads(get(u, hm, 12) or '{}').get('Datas') or {}
    except Exception:
        d = {}
    status = d.get('SGZT') or '—'
    maxsg = d.get('MAXSG')
    # 规范化上限
    lim = None
    try:
        v = float(maxsg)
        if v > 0 and v < 1e8:  # 排除哨兵值
            lim = int(v) if v == int(v) else v
    except (TypeError, ValueError):
        pass
    return {
        'status': status,
        'limit': lim,
        'link': link_code,
        'link_name': d.get('SHORTNAME'),
    }


def load_cache():
    p = os.path.join(BASE_DIR, 'cache.json')
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding='utf-8'))
        except Exception:
            pass
    return None


def save_cache(data):
    json.dump(data, open(os.path.join(BASE_DIR, 'cache.json'), 'w', encoding='utf-8'),
              ensure_ascii=False, separators=(',', ':'))


def main():
    print('开始抓取美股ETF速览数据...', flush=True)
    codes = [f[0] for f in FUNDS]
    quotes = fetch_quotes(codes)
    print(f'  行情: {len(quotes)} 条', flush=True)

    items = []
    for code, short, comp, grp, link, tracking in FUNDS:
        q = quotes.get(code, {})
        t = fetch_ttjj(code)
        lim = fetch_limit(link)
        y1 = fetch_y1_price(code)  # 近1年场内价格涨幅（截图口径）
        if y1 is None:
            y1 = t['y1']  # 回退到净值口径
        price = q.get('price')
        nav = t['nav']
        prem = round((price - nav) / nav * 100, 2) if (price and nav) else None
        item = {
            'code': code,
            'short': short,
            'company': comp,
            'group': grp,
            'price': price,
            'amount': round(q.get('amount_wan', 0) / 1e4, 2) if q.get('amount_wan') else None,  # 亿元
            'scale': t['scale'],
            'y1': y1,
            'tracking': tracking,
            'premium': prem,
            'fee': t['fee'],
            'limit_status': lim['status'],
            'limit': lim['limit'],
            'link': lim['link'],
            'link_name': lim['link_name'],
            'nav_date': t['nav_date'],
        }
        items.append(item)
        print(f"  {code} {short:5s} 规模{item['scale']:7.1f}亿 成交{item['amount']}亿 "
              f"1年{item['y1']}% 溢价{prem}% 费{item['fee']}% 限额{lim['status']}/{lim['limit']}", flush=True)
        time.sleep(0.15)

    now = datetime.datetime.now(TZ8)
    out = {
        'generated_at': now.strftime('%Y-%m-%d %H:%M (北京时间)'),
        'date': now.strftime('%m.%d'),
        'weekday': ['周一','周二','周三','周四','周五','周六','周日'][now.weekday()],
        'trade_date': max((i['nav_date'] for i in items if i.get('nav_date')), default=''),
        'source': '腾讯行情 + 天天基金',
        'groups': GROUP_NAME,
        'group_tips': GROUP_TIP,
        'rf_note': '年化误差=基金定期报告披露的年跟踪误差（静态，季度核查）；限额=场外联接基金单日申购上限',
        'items': items,
    }
    path = os.path.join(BASE_DIR, 'data.json')
    json.dump(out, open(path, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    save_cache(out)
    print(f'已写出 data.json，共 {len(items)} 只基金，数据日 {out["trade_date"]}', flush=True)


if __name__ == '__main__':
    main()
