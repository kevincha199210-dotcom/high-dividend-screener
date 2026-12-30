"""
纯高股息基本面（原始策略）每日收盘选股引擎。

数据源：
- 东方财富数据中心 RPT_SHAREBONUS_DET（近 3 年股权登记日分红数据）
- 腾讯财经 qt.gtimg.cn（最新收盘价、开盘价、涨跌停价、总市值、PE-TTM）
- 东方财富 F10 ZYZBAjaxNew?type=2（最新单季度财务指标）
"""
import argparse
import datetime
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Optional

import pandas as pd
import requests
from requests.adapters import HTTPAdapter

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
DATA_DIR = os.path.join(PUBLIC_DIR, "data")
HISTORY_DIR = os.path.join(DATA_DIR, "history")
LATEST_PATH = os.path.join(DATA_DIR, "latest.json")
MANIFEST_PATH = os.path.join(DATA_DIR, "manifest.json")
CACHE_DIR = os.path.join(BASE_DIR, "cache")
FIN_CACHE_PATH = os.path.join(CACHE_DIR, "fin_cache.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://data.eastmoney.com/",
}

_local = threading.local()


def _get_session() -> requests.Session:
    if not hasattr(_local, "session"):
        s = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
        s.mount("https://", adapter)
        s.headers.update(HEADERS)
        _local.session = s
    return _local.session


def _safe_float(x) -> Optional[float]:
    try:
        if x is None or x == "":
            return None
        return float(x)
    except Exception:
        return None


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not pd.isna(v)


def _fetch_div_page(pn: int, time0_str: str, time1_str: str, pz: int = 500):
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    params = {
        "reportName": "RPT_SHAREBONUS_DET",
        "columns": (
            "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,"
            "EQUITY_RECORD_DATE,EX_DIVIDEND_DATE,PRETAX_BONUS_RMB,"
            "TOTAL_SHARES,ASSIGN_PROGRESS,REPORT_DATE"
        ),
        "pageSize": pz,
        "pageNumber": pn,
        "sortColumns": "EQUITY_RECORD_DATE,SECURITY_CODE",
        "sortTypes": "-1,1",
        "filter": f"(EQUITY_RECORD_DATE>='{time0_str}')(EQUITY_RECORD_DATE<='{time1_str}')",
    }
    for attempt in range(5):
        try:
            r = _get_session().get(url, params=params, timeout=25)
            d = r.json()
            res = d.get("result")
            if res and res.get("data") is not None:
                return res["count"], res["pages"], res["data"]
        except Exception as e:
            if attempt == 4:
                raise RuntimeError(f"拉取分红数据失败 (page={pn}): {e}") from e
            time.sleep(0.5 * (attempt + 1))
    return 0, 0, []


def _fetch_all_dividends(time0_str: str, time1_str: str, on_progress=None):
    count, pages, first_data = _fetch_div_page(1, time0_str, time1_str, 500)
    if pages <= 0:
        raise RuntimeError("分红接口返回为空")
    all_rows = list(first_data)
    done = 1
    if on_progress:
        on_progress("dividends", 5 + int(25 * done / pages), f"拉取近3年分红记录 {done}/{pages} 页（共 {count} 条）")
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_fetch_div_page, pn, time0_str, time1_str, 500) for pn in range(2, pages + 1)]
        for f in as_completed(futs):
            _, _, data = f.result()
            all_rows.extend(data)
            done += 1
            if on_progress and (done % 3 == 0 or done == pages):
                pct = 5 + int(25 * done / pages)
                on_progress("dividends", pct, f"拉取近3年分红记录 {done}/{pages} 页（共 {count} 条）")
    return all_rows


def _fetch_tx_batch(tx_codes):
    url = "https://qt.gtimg.cn/q=" + ",".join(tx_codes)
    for attempt in range(5):
        try:
            r = _get_session().get(url, timeout=15)
            r.encoding = "gbk"
            out = {}
            for line in r.text.strip().split("\n"):
                if '="' not in line:
                    continue
                lhs, rest = line.split('="', 1)
                tx_sym = lhs.replace("v_", "").strip()
                val = rest.rsplit('"', 1)[0]
                if not val:
                    continue
                parts = val.split("~")
                if len(parts) < 55:
                    continue
                out[tx_sym] = parts
            return out
        except Exception as e:
            if attempt == 4:
                raise RuntimeError(f"拉取腾讯行情失败: {e}") from e
            time.sleep(0.5 * (attempt + 1))
    return {}


def _fetch_zyzb_single_q(em_code: str):
    url = "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/ZYZBAjaxNew"
    params = {"type": 2, "code": em_code}
    for attempt in range(4):
        try:
            r = _get_session().get(url, params=params, timeout=15)
            d = r.json()
            data = d.get("data")
            if data and len(data) > 0:
                return em_code, data[0]
            return em_code, None
        except Exception:
            if attempt == 3:
                return em_code, None
            time.sleep(0.4 * (attempt + 1))
    return em_code, None


def _load_fin_cache(cache_path: str = FIN_CACHE_PATH) -> dict:
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_fin_cache(cache: dict, cache_path: str = FIN_CACHE_PATH) -> None:
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    tmp_path = cache_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(tmp_path, cache_path)


def _list_history_dates(history_dir: str) -> list:
    if not os.path.exists(history_dir):
        return []
    dates = []
    for name in os.listdir(history_dir):
        if name.endswith(".json") and len(name) == 15:
            d = name[:-5]
            try:
                datetime.datetime.strptime(d, "%Y-%m-%d")
                dates.append(d)
            except ValueError:
                pass
    dates.sort(reverse=True)
    return dates


def _atomic_write_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def run_screen(
    force_fin: bool = False,
    on_progress: Optional[Callable[[str, int, str], None]] = None,
    out_dir: Optional[str] = None,
    cache_dir: Optional[str] = None,
) -> dict:
    """执行原始策略完整选股并写入 latest.json、manifest.json 与 history/{trade_date}.json。"""
    target_data_dir = os.path.abspath(out_dir) if out_dir else DATA_DIR
    target_history_dir = os.path.join(target_data_dir, "history")
    target_latest_path = os.path.join(target_data_dir, "latest.json")
    target_manifest_path = os.path.join(target_data_dir, "manifest.json")
    target_cache_dir = os.path.abspath(cache_dir) if cache_dir else CACHE_DIR
    target_fin_cache_path = os.path.join(target_cache_dir, "fin_cache.json")

    os.makedirs(target_history_dir, exist_ok=True)
    os.makedirs(target_cache_dir, exist_ok=True)

    today = datetime.date.today()
    # 先按本地日期往前多取 10 天余量，确定真实交易日后再精确裁剪 365*3 天窗口
    query_end = today
    query_start = query_end - datetime.timedelta(days=365 * 3 + 10)

    if on_progress:
        on_progress("init", 2, "正在初始化并查询近3年分红记录...")

    divs_raw = _fetch_all_dividends(
        query_start.strftime("%Y-%m-%d"),
        query_end.strftime("%Y-%m-%d"),
        on_progress=on_progress,
    )

    # 仅保留沪深 A 股（排除 4*, 8*, 68*, 92* 及 B 股 20*, 90*）
    secucodes = sorted(
        {
            d["SECUCODE"]
            for d in divs_raw
            if d.get("SECUCODE") and d["SECUCODE"].endswith((".SH", ".SZ"))
        }
    )
    filtered_secus = []
    for sc in secucodes:
        code = sc.split(".")[0]
        if code[0] in ("4", "8") or code[:2] in ("68", "92", "20", "90"):
            continue
        filtered_secus.append(sc)

    if not filtered_secus:
        raise RuntimeError("未找到符合条件的沪深股票代码")

    # 批量拉取腾讯财经行情
    tx_list = [sc.split(".")[1].lower() + sc.split(".")[0] for sc in filtered_secus]
    batches = [tx_list[i : i + 70] for i in range(0, len(tx_list), 70)]
    quotes = {}
    done_b = 0
    total_b = len(batches)
    if on_progress:
        on_progress("quotes", 32, f"正在拉取 {len(filtered_secus)} 只沪深A股最新行情...")
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = [ex.submit(_fetch_tx_batch, b) for b in batches]
        for f in as_completed(futs):
            quotes.update(f.result())
            done_b += 1
            if on_progress and (done_b % 5 == 0 or done_b == total_b):
                pct = 32 + int(28 * done_b / total_b)
                on_progress("quotes", pct, f"拉取沪深A股行情批次 {done_b}/{total_b}")

    if not quotes:
        raise RuntimeError("腾讯行情接口返回为空")

    # 自动识别最新交易日（取绝大多数股票的行情日期）
    date_counts = (
        pd.Series([p[30][:8] for p in quotes.values() if len(p) > 30 and len(p[30]) >= 8])
        .value_counts()
    )
    if date_counts.empty:
        raise RuntimeError("无法从行情中解析交易日期")
    trade_date_compact = str(date_counts.index[0])
    trade_date_obj = datetime.datetime.strptime(trade_date_compact, "%Y%m%d").date()
    trade_date_str = trade_date_obj.strftime("%Y-%m-%d")

    # 精确裁剪 3 年分红窗口 [trade_date - 365*3, trade_date]
    win_start_obj = trade_date_obj - datetime.timedelta(days=365 * 3)
    win_start_str = win_start_obj.strftime("%Y-%m-%d")
    win_end_str = trade_date_str

    if on_progress:
        on_progress("filter", 62, f"正在按 {trade_date_str} 收盘数据筛选股票池与3年股息率...")

    choice = {}
    filter_counts = {
        "total_checked": len(filtered_secus),
        "no_quote": 0,
        "st": 0,
        "paused": 0,
        "limit_up": 0,
        "limit_down": 0,
        "kept": 0,
    }
    for sc in filtered_secus:
        code, mkt = sc.split(".")
        parts = quotes.get(mkt.lower() + code)
        if not parts:
            filter_counts["no_quote"] += 1
            continue
        name = parts[1].strip()
        if "ST" in name.upper() or "*" in name or "退" in name:
            filter_counts["st"] += 1
            continue

        close_price = _safe_float(parts[3])
        pre_close = _safe_float(parts[4])
        day_open = _safe_float(parts[5])
        vol = _safe_float(parts[6])
        ts = parts[30] if len(parts) > 30 else ""
        pe_ttm = _safe_float(parts[39])
        mcap_yi = _safe_float(parts[45])
        high_limit = _safe_float(parts[47])
        low_limit = _safe_float(parts[48])
        total_shares = _safe_float(parts[73]) if len(parts) > 73 else None

        if not (day_open and day_open > 0 and close_price and close_price > 0):
            filter_counts["paused"] += 1
            continue
        if not ts.startswith(trade_date_compact) or (vol is not None and vol <= 0):
            filter_counts["paused"] += 1
            continue
        if not (mcap_yi and mcap_yi > 0):
            filter_counts["paused"] += 1
            continue

        if high_limit and close_price >= high_limit - 1e-6:
            filter_counts["limit_up"] += 1
            continue
        if low_limit and close_price <= low_limit + 1e-6:
            filter_counts["limit_down"] += 1
            continue

        chg_pct = ((close_price / pre_close - 1.0) * 100.0) if (pre_close and pre_close > 0) else 0.0
        trigger_hl98 = bool(high_limit and close_price >= high_limit * 0.98)
        jq_code = f"{code}.XSHG" if mkt == "SH" else f"{code}.XSHE"
        choice[code] = {
            "code": code,
            "jq_code": jq_code,
            "em_code": f"{mkt}{code}",
            "name": name,
            "close": round(close_price, 2),
            "day_open": round(day_open, 2),
            "pre_close": round(pre_close, 2) if pre_close is not None else None,
            "chg_pct": round(chg_pct, 2),
            "high_limit": round(high_limit, 2) if high_limit is not None else None,
            "trigger_hl98": trigger_hl98,
            "mcap_yi": mcap_yi,
            "mcap_rmb": mcap_yi * 1e8,
            "pe_ttm": pe_ttm,
            "total_shares": total_shares,
        }
        filter_counts["kept"] += 1

    # 去重并汇总近 3 年分红
    seen = set()
    div_rows = []
    for d in divs_raw:
        rec_dt = str(d.get("EQUITY_RECORD_DATE") or "")[:10]
        if not rec_dt or rec_dt < win_start_str or rec_dt > win_end_str:
            continue
        code = str(d.get("SECURITY_CODE") or "")
        if code not in choice:
            continue
        key = (code, rec_dt, d.get("REPORT_DATE"), d.get("PRETAX_BONUS_RMB"))
        if key in seen:
            continue
        seen.add(key)
        bonus_per10 = d.get("PRETAX_BONUS_RMB")
        total_shares = d.get("TOTAL_SHARES")
        if _is_num(bonus_per10) and bonus_per10 > 0:
            if _is_num(total_shares) and total_shares > 0:
                bonus_rmb = (bonus_per10 / 10.0) * total_shares
            else:
                approx_shares = choice[code]["total_shares"] or (
                    choice[code]["mcap_rmb"] / choice[code]["close"]
                )
                bonus_rmb = (bonus_per10 / 10.0) * approx_shares
        else:
            bonus_rmb = 0.0
        div_rows.append({"code": code, "bonus_rmb": bonus_rmb})

    if not div_rows:
        raise RuntimeError("匹配到的分红记录为空")

    div_sum = pd.DataFrame(div_rows).groupby("code")["bonus_rmb"].sum().reset_index()
    records = []
    for _, r in div_sum.iterrows():
        c = choice[r["code"]]
        rec = dict(c)
        rec["bonus_3y_yi"] = r["bonus_rmb"] / 1e8
        rec["dividend_ratio_3y"] = r["bonus_rmb"] / c["mcap_rmb"]
        records.append(rec)

    dr = pd.DataFrame(records).sort_values("dividend_ratio_3y", ascending=False).reset_index(drop=True)
    n_total = len(dr)
    n_top10 = int(0.1 * n_total)
    n_top12 = int(0.12 * n_total)
    cutoff_div_3y_pct = float(dr.loc[n_top10 - 1, "dividend_ratio_3y"] * 100.0) if n_top10 > 0 else 0.0

    top12 = dr.iloc[:n_top12].copy()
    top12["div_rank"] = top12.index + 1
    top12["in_top10"] = top12.index < n_top10
    cand_list = top12.to_dict("records")

    # 拉取单季度财务数据（带本地缓存，同日重跑极快）
    today_str = today.strftime("%Y-%m-%d")
    fin_cache = {} if force_fin else _load_fin_cache(target_fin_cache_path)
    need_codes = []
    for c in cand_list:
        ec = c["em_code"]
        entry = fin_cache.get(ec)
        if not entry or entry.get("fetched_date") != today_str or not entry.get("data"):
            need_codes.append(ec)

    if on_progress:
        on_progress(
            "financials",
            66,
            f"正在获取候选池单季财报（缓存命中 {len(cand_list) - len(need_codes)}，需拉取 {len(need_codes)}）...",
        )

    if need_codes:
        done_f = 0
        total_f = len(need_codes)
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(_fetch_zyzb_single_q, ec) for ec in need_codes]
            for f in as_completed(futs):
                ec, row = f.result()
                if row:
                    fin_cache[ec] = {"fetched_date": today_str, "data": row}
                done_f += 1
                if on_progress and (done_f % 25 == 0 or done_f == total_f):
                    pct = 66 + int(28 * done_f / total_f)
                    on_progress("financials", pct, f"拉取单季财报 {done_f}/{total_f}")
        _save_fin_cache(fin_cache, target_fin_cache_path)

    if on_progress:
        on_progress("scoring", 96, "正在执行 PEG 与单季业绩筛选...")

    # 按原始策略阈值严格筛选：0.1 < PEG < 2, 单季营收同比 > 3, 单季净利同比 > 8, 单季扣非 ROE > 4.5
    passed = []
    borderline = []
    report_dates = []

    for c in cand_list:
        entry = fin_cache.get(c["em_code"])
        f = entry.get("data") if entry else None
        if not f:
            continue

        rdate = str(f.get("REPORT_DATE") or "")[:10]
        if rdate:
            report_dates.append(rdate)

        rev_yoy = _safe_float(f.get("TOTALOPERATEREVETZ"))
        np_yoy = _safe_float(f.get("PARENTNETPROFITTZ"))
        roe_q = _safe_float(f.get("ROE_DILUTED"))
        pnp = _safe_float(f.get("PARENTNETPROFIT"))
        dpnp = _safe_float(f.get("DEDU_PARENT_PROFIT"))

        inc_ret = (roe_q * dpnp / pnp) if (roe_q is not None and pnp and dpnp is not None) else None
        pe = c["pe_ttm"]
        peg = (pe / np_yoy) if (pe is not None and np_yoy) else None

        if rev_yoy is None or np_yoy is None or inc_ret is None or peg is None:
            continue

        pass_fin = (0.1 < peg < 2.0) and (rev_yoy > 3.0) and (np_yoy > 8.0) and (inc_ret > 4.5)
        pass_orig = bool(c["in_top10"]) and pass_fin

        item = {
            "jq_code": c["jq_code"],
            "code": c["code"],
            "name": c["name"],
            "close": c["close"],
            "day_open": c["day_open"],
            "pre_close": c["pre_close"],
            "chg_pct": c["chg_pct"],
            "mcap_yi": round(c["mcap_yi"], 2),
            "div_3y_pct": round(c["dividend_ratio_3y"] * 100.0, 2),
            "div_rank": int(c["div_rank"]),
            "pe_ttm": round(pe, 2),
            "peg": round(peg, 4),
            "rev_yoy": round(rev_yoy, 2),
            "np_yoy": round(np_yoy, 2),
            "inc_return_q": round(inc_ret, 2),
            "roe_q": round(roe_q, 2),
            "report_date": rdate,
            "near_div_cutoff": bool(c["div_rank"] >= n_top10 - 15),
            "trigger_hl98": bool(c["trigger_hl98"]),
        }

        if pass_orig:
            passed.append(item)
        else:
            near_orig = (
                bool(c["in_top10"])
                and (0.07 < peg < 2.1)
                and (rev_yoy > 2.5)
                and (np_yoy > 6.5)
                and (inc_ret > 4.0)
            )
            border_div = (not bool(c["in_top10"])) and pass_fin
            if near_orig or border_div:
                reasons = []
                if not c["in_top10"]:
                    reasons.append(f"股息率排名 #{c['div_rank']}（门槛 #{n_top10}）")
                if not (0.1 < peg < 2.0):
                    reasons.append(f"PEG={peg:.4f}（需 0.1~2）")
                if not (rev_yoy > 3.0):
                    reasons.append(f"单季营收同比={rev_yoy:.2f}%（需 >3%）")
                if not (np_yoy > 8.0):
                    reasons.append(f"单季净利同比={np_yoy:.2f}%（需 >8%）")
                if not (inc_ret > 4.5):
                    reasons.append(f"单季扣非ROE={inc_ret:.2f}%（需 >4.5%）")
                b_item = dict(item)
                b_item["reason"] = "；".join(reasons)
                borderline.append(b_item)

    # 默认按聚宽代码升序（决定 stockset[:5]），前端可自由切换股息率降序
    passed.sort(key=lambda x: x["code"])
    borderline.sort(key=lambda x: x["div_3y_pct"], reverse=True)

    latest_report_date = pd.Series(report_dates).value_counts().index[0] if report_dates else ""
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    result = {
        "trade_date": trade_date_str,
        "updated_at": now_str,
        "dividend_window": [win_start_str, win_end_str],
        "report_date": latest_report_date,
        "strategy_rules": {
            "dividend_years": 3,
            "dividend_top_pct": 10,
            "peg_min": 0.1,
            "peg_max": 2.0,
            "rev_yoy_min": 3.0,
            "np_yoy_min": 8.0,
            "inc_return_min": 4.5,
            "stock_num": 5,
        },
        "stats": {
            "total_div_stocks": n_total,
            "top10_count": n_top10,
            "cutoff_div_3y_pct": round(cutoff_div_3y_pct, 2),
            "passed_count": len(passed),
            "borderline_count": len(borderline),
            "stock_num": 5,
            "filter_counts": filter_counts,
        },
        "passed": passed,
        "borderline": borderline,
    }

    _atomic_write_json(target_latest_path, result)
    _atomic_write_json(os.path.join(target_history_dir, f"{trade_date_str}.json"), result)
    manifest = {
        "latest_trade_date": trade_date_str,
        "updated_at": now_str,
        "history_dates": _list_history_dates(target_history_dir),
    }
    _atomic_write_json(target_manifest_path, manifest)

    if on_progress:
        on_progress("done", 100, f"完成！{trade_date_str} 共选出 {len(passed)} 只股票")

    return result


def main():
    parser = argparse.ArgumentParser(description="纯高股息基本面（原始策略）选股脚本")
    parser.add_argument("--force-fin", action="store_true", help="忽略本地缓存，强制刷新单季财报")
    parser.add_argument("--out-dir", default=None, help="自定义输出数据目录（默认 public/data）")
    parser.add_argument("--cache-dir", default=None, help="自定义财报缓存目录（默认 cache）")
    args = parser.parse_args()

    def _printer(step, pct, msg):
        print(f"[{pct:3d}%] {msg}", flush=True)

    res = run_screen(
        force_fin=args.force_fin,
        on_progress=_printer,
        out_dir=args.out_dir,
        cache_dir=args.cache_dir,
    )
    print(f"\n=== {res['trade_date']} 选股结果（共 {res['stats']['passed_count']} 只）===", flush=True)
    for i, s in enumerate(res["passed"], 1):
        tag = "[目标前5]" if i <= res["stats"]["stock_num"] else "[备选]"
        print(
            f"{i}. {tag} {s['jq_code']} {s['name']} | 收盘 {s['close']:.2f} ({s['chg_pct']:+.2f}%) "
            f"| 3年股息率 {s['div_3y_pct']:.2f}% (#{s['div_rank']}) | PEG {s['peg']:.4f} "
            f"| 营收同比 {s['rev_yoy']:.2f}% | 净利同比 {s['np_yoy']:.2f}% | 扣非ROE {s['inc_return_q']:.2f}%",
            flush=True,
        )


if __name__ == "__main__":
    main()
