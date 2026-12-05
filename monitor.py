#!/usr/bin/env python3
"""
PS5 Slim / PS5 Pro / PS5 GTA 6 DualSense 跨平台庫存與價格監控機器人
支援平台：
  - Sony Store 台灣官網（分類頁 + 商品直連頁）
  - 宏碁遊戲（免登入即時讀取 data-qty 庫存 + 新上架探索）
  - 巴哈姆特商城（商品直連頁 + 關鍵字搜尋）
  - PChome 24h（v4.3 搜尋 API + ecapi-cdn 庫存按鈕 API）
  - momo 購物網 / 普雷伊（自訂商品直連頁 + WAF 防誤判偵測）

設計用於 GitHub Actions 雲端背景排程，也支援本機單次或常駐模式。
"""

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from bs4 import BeautifulSoup

TW_TZ = timezone(timedelta(hours=8))
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
STATE_PATH = BASE_DIR / "state.json"
REPORT_DIR = BASE_DIR / "reports"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}


def now_tw_str() -> str:
    return datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S")


def load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_price(text: str) -> Optional[int]:
    if not text:
        return None
    m = re.search(r"(\d[\d,]{2,})", str(text))
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def classify_target(name: str, fallback_category: str = "") -> Optional[str]:
    low = name.lower()
    if ("gta" in low or "grand theft auto" in low) and (
        "dualsense" in low or "控制器" in name or "手把" in name
    ):
        return "gta6_controller"
    if any(k in low for k in ("ps5 pro", "playstation 5 pro", "playstation®5 pro", "cfi-7018", "cfi-7118")):
        return "ps5_pro"
    if "ps5" in low or "playstation 5" in low or "playstation®5" in low:
        if "數位" in name or "digital" in low or "2118b" in low or "2018b" in low:
            return "ps5_slim_digital"
        if "slim" in low or "薄型" in name or "光碟版" in name or "2118a" in low or "2018a" in low:
            return "ps5_slim_disc"
    return fallback_category or None


def is_excluded(name: str, exclude_keywords: List[str]) -> bool:
    for kw in exclude_keywords:
        if kw.lower() in name.lower():
            return True
    return False


def is_bundle(name: str, bundle_keywords: List[str]) -> bool:
    for kw in bundle_keywords:
        if kw.lower() in name.lower():
            return True
    return False


def is_waf_or_blocked(status_code: int, body: str) -> bool:
    if status_code in (403, 429, 503):
        return True
    low = body.lower()
    block_markers = (
        "access denied",
        "edgesuite.net",
        "aws-waf-challenge",
        "awswaf",
        "cf-browser-verification",
        "just a moment...",
        "captcha-delivery",
    )
    return any(m in low for m in block_markers)


def make_result(
    item_id: str,
    platform: str,
    name: str,
    url: str,
    status: str,
    category: str = "",
    price: Optional[int] = None,
    qty: Optional[int] = None,
    bundle: bool = False,
    note: str = "",
) -> Dict[str, Any]:
    return {
        "id": item_id,
        "platform": platform,
        "category": category,
        "name": name,
        "url": url,
        "status": status,  # IN_STOCK | PREORDER | OUT_OF_STOCK | BLOCKED | ERROR
        "price": price,
        "qty": qty,
        "bundle": bundle,
        "note": note,
        "checked_at": now_tw_str(),
    }


def check_sony_category(
    session: requests.Session, cfg: Dict[str, Any], timeout: int
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    scanner = cfg.get("discovery_scanners", {}).get("sony_category", {})
    if not scanner.get("enabled"):
        return results

    url = scanner["url"]
    direct_by_url = {
        t["url"]: t
        for t in cfg.get("direct_targets", [])
        if t.get("adapter") == "sony"
    }
    seen_urls = set()

    try:
        resp = session.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
        if is_waf_or_blocked(resp.status_code, resp.text):
            return [
                make_result(
                    "sony_category",
                    "Sony Store 台灣官網",
                    "PS5 專區分類頁",
                    url,
                    "BLOCKED",
                    note=f"HTTP {resp.status_code}",
                )
            ]
        soup = BeautifulSoup(resp.text, "html.parser")
        for li in soup.select("li.solid-shadow__item"):
            link_el = li.select_one('a[href^="/product/show/"]')
            name_el = li.select_one(".name")
            if not link_el or not name_el:
                continue
            item_url = "https://store.sony.com.tw" + link_el["href"].strip()
            raw_name = html.unescape(name_el.get_text(" ", strip=True))
            sku = li.get("data-product-id", "").strip()
            price_el = li.select_one(".price__new")
            price = parse_price(price_el.get_text(strip=True)) if price_el else None
            alert_el = li.select_one("span.alert")
            alert_text = alert_el.get_text(strip=True) if alert_el else ""

            target_meta = direct_by_url.get(item_url)
            if not target_meta:
                if is_excluded(raw_name, cfg.get("exclude_keywords", [])):
                    continue
                cat = classify_target(raw_name)
                if not cat:
                    continue
                item_id = f"sony_{sku or item_url.rsplit('/', 1)[-1]}"
                display_name = f"{raw_name} ({sku})" if sku and sku not in raw_name else raw_name
            else:
                cat = target_meta["category"]
                item_id = target_meta["id"]
                display_name = target_meta["name"]

            if any(k in alert_text for k in ("缺貨", "售完", "停售", "補貨")):
                status = "OUT_OF_STOCK"
            elif "預購" in alert_text:
                status = "PREORDER"
            else:
                status = "IN_STOCK"

            seen_urls.add(item_url)
            results.append(
                make_result(
                    item_id=item_id,
                    platform="Sony Store 台灣官網",
                    name=display_name,
                    url=item_url,
                    status=status,
                    category=cat,
                    price=price,
                    bundle=is_bundle(raw_name, cfg.get("bundle_keywords", [])),
                    note=alert_text,
                )
            )
    except Exception as exc:
        results.append(
            make_result(
                "sony_category",
                "Sony Store 台灣官網",
                "PS5 專區分類頁",
                url,
                "ERROR",
                note=str(exc)[:120],
            )
        )

    # 若有指定直連商品沒出現在分類頁，補查直連頁
    for target_url, target in direct_by_url.items():
        if target_url in seen_urls:
            continue
        try:
            r = session.get(target_url, headers=DEFAULT_HEADERS, timeout=timeout)
            if is_waf_or_blocked(r.status_code, r.text):
                status = "BLOCKED"
                note = f"HTTP {r.status_code}"
                price = None
            else:
                text = r.text
                price = parse_price(
                    (re.search(r"NT\$\s*[\d,]+|\$[\d,]+", text) or [None])[0] or ""
                )
                if "缺貨中" in text or "貨到通知" in text or "已售完" in text:
                    status = "OUT_OF_STOCK"
                    note = "缺貨中"
                elif "立即預購" in text or "預購" in text:
                    status = "PREORDER"
                    note = "預購"
                elif "加入購物車" in text or "立即購買" in text:
                    status = "IN_STOCK"
                    note = "可購買"
                else:
                    status = "OUT_OF_STOCK"
                    note = "未見購買按鈕"
            results.append(
                make_result(
                    item_id=target["id"],
                    platform=target["platform"],
                    name=target["name"],
                    url=target_url,
                    status=status,
                    category=target["category"],
                    price=price,
                    note=note,
                )
            )
        except Exception as exc:
            results.append(
                make_result(
                    item_id=target["id"],
                    platform=target["platform"],
                    name=target["name"],
                    url=target_url,
                    status="ERROR",
                    category=target["category"],
                    note=str(exc)[:120],
                )
            )

    return results


def check_acergaming(
    session: requests.Session, cfg: Dict[str, Any], timeout: int
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    headers = dict(DEFAULT_HEADERS)
    cookie = os.environ.get("ACERGAMING_COOKIE", "").strip()
    if cookie:
        headers["Cookie"] = cookie

    direct_targets = [
        t for t in cfg.get("direct_targets", []) if t.get("adapter") == "acergaming"
    ]
    checked_urls = set()

    def inspect_detail(
        item_id: str, name: str, url: str, category: str
    ) -> Dict[str, Any]:
        try:
            r = session.get(url, headers=headers, timeout=timeout)
            if is_waf_or_blocked(r.status_code, r.text):
                return make_result(
                    item_id, "宏碁遊戲", name, url, "BLOCKED", category, note=f"HTTP {r.status_code}"
                )
            text = r.text
            qty_match = re.search(r'<main[^>]*data-qty="(\d+)"', text)
            qty = int(qty_match.group(1)) if qty_match else None

            price = None
            ld_price = re.search(r'"lowPrice"\s*:\s*(\d+)', text)
            if ld_price:
                price = int(ld_price.group(1))
            else:
                dp = re.search(r'data-price="([\d,]+)"', text)
                if dp:
                    price = parse_price(dp.group(1))

            if qty is not None:
                if qty > 0:
                    status = "PREORDER" if "預購" in name else "IN_STOCK"
                    note = f"庫存 {qty}"
                else:
                    status = "OUT_OF_STOCK"
                    note = "庫存 0"
            elif "貨到通知" in text or "已售完" in text or "補貨中" in text:
                status = "OUT_OF_STOCK"
                note = "貨到通知"
            elif "addcartButton" in text and "加入購物車" in text:
                status = "IN_STOCK"
                note = "可加入購物車"
            else:
                status = "OUT_OF_STOCK"
                note = "未見庫存"

            return make_result(
                item_id=item_id,
                platform="宏碁遊戲",
                name=name,
                url=url,
                status=status,
                category=category,
                price=price,
                qty=qty,
                bundle=is_bundle(name, cfg.get("bundle_keywords", [])),
                note=note,
            )
        except Exception as exc:
            return make_result(
                item_id, "宏碁遊戲", name, url, "ERROR", category, note=str(exc)[:120]
            )

    for target in direct_targets:
        checked_urls.add(target["url"].split("?")[0])
        results.append(
            inspect_detail(target["id"], target["name"], target["url"], target["category"])
        )

    # 探索宏碁遊戲分類頁是否有新上架（例如 PS5 Pro）
    scanner = cfg.get("discovery_scanners", {}).get("acergaming_categories", {})
    if scanner.get("enabled"):
        for cat_url in scanner.get("urls", []):
            try:
                r = session.get(cat_url, headers=headers, timeout=timeout)
                if r.status_code != 200 or is_waf_or_blocked(r.status_code, r.text):
                    continue
                soup = BeautifulSoup(r.text, "html.parser")
                for card in soup.select(".productItem"):
                    a = card.select_one('a[href*="/product/detail/"]')
                    if not a:
                        continue
                    detail_url = a["href"].split("?")[0]
                    if detail_url in checked_urls:
                        continue
                    title_el = card.select_one("h3.d-none") or card.select_one(".tit")
                    if not title_el:
                        continue
                    title = html.unescape(title_el.get_text(" ", strip=True))
                    if is_excluded(title, cfg.get("exclude_keywords", [])):
                        continue
                    cat = classify_target(title)
                    if not cat:
                        continue
                    checked_urls.add(detail_url)
                    slug = detail_url.rsplit("/", 1)[-1]
                    results.append(inspect_detail(f"acer_{slug}", title, detail_url, cat))
            except Exception:
                continue

    return results


def check_bahamut(
    session: requests.Session, cfg: Dict[str, Any], timeout: int
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    seen_sns = set()

    def parse_item_page(item_id: str, name: str, url: str, category: str) -> Dict[str, Any]:
        try:
            r = session.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
            if is_waf_or_blocked(r.status_code, r.text):
                return make_result(
                    item_id, "巴哈姆特商城", name, url, "BLOCKED", category, note=f"HTTP {r.status_code}"
                )
            soup = BeautifulSoup(r.text, "html.parser")
            text = r.text
            price = None
            m_ld = re.search(r'"price"\s*:\s*"?([\d,]+)"?', text)
            if m_ld:
                price = parse_price(m_ld.group(1))
            if price is None:
                m_price = re.search(r"NT\$?\s*([\d,]+)", text)
                if m_price:
                    price = parse_price(m_price.group(1))

            if any(k in text for k in ("補貨通知我", "已售完", "缺貨", "停止訂購", "已結束")):
                status = "OUT_OF_STOCK"
                note = "補貨通知/缺貨"
            elif any(k in text for k in ("立即預購", "我要預購")):
                status = "PREORDER"
                note = "開放預購"
            elif any(k in text for k in ("我要購買", "立即購買", "加入購物車")):
                status = "IN_STOCK"
                note = "可購買"
            else:
                status = "OUT_OF_STOCK"
                note = "未見購買按鈕"

            return make_result(
                item_id=item_id,
                platform="巴哈姆特商城",
                name=name,
                url=url,
                status=status,
                category=category,
                price=price,
                bundle=is_bundle(name, cfg.get("bundle_keywords", [])),
                note=note,
            )
        except Exception as exc:
            return make_result(
                item_id, "巴哈姆特商城", name, url, "ERROR", category, note=str(exc)[:120]
            )

    for target in cfg.get("direct_targets", []):
        if target.get("adapter") != "bahamut":
            continue
        m_sn = re.search(r"sn=(\d+)", target["url"])
        if m_sn:
            seen_sns.add(m_sn.group(1))
        results.append(
            parse_item_page(target["id"], target["name"], target["url"], target["category"])
        )

    scanner = cfg.get("discovery_scanners", {}).get("bahamut_keywords", {})
    if scanner.get("enabled"):
        for q in scanner.get("queries", []):
            kw = q["keyword"]
            search_url = f"https://buy.gamer.com.tw/search.php?kw={urllib.parse.quote(kw)}"
            try:
                r = session.get(search_url, headers=DEFAULT_HEADERS, timeout=timeout)
                if r.status_code != 200 or is_waf_or_blocked(r.status_code, r.text):
                    continue
                soup = BeautifulSoup(r.text, "html.parser")
                for card in soup.select("div.products-card"):
                    name_a = card.select_one("a.products-name")
                    if not name_a:
                        continue
                    href = name_a.get("href", "")
                    m_sn = re.search(r"sn=(\d+)", href)
                    if not m_sn or m_sn.group(1) in seen_sns:
                        continue
                    sn = m_sn.group(1)
                    title = html.unescape(name_a.get("title") or name_a.get_text(" ", strip=True))
                    if is_excluded(title, cfg.get("exclude_keywords", [])):
                        continue
                    cat = classify_target(title)
                    if not cat:
                        continue
                    seen_sns.add(sn)
                    price_el = card.select_one("p.products-price")
                    price = parse_price(price_el.get_text(strip=True)) if price_el else None
                    btn_el = card.select_one("a.btn-buy-now")
                    btn_text = btn_el.get_text(strip=True) if btn_el else ""
                    if any(k in btn_text for k in ("補貨", "售完", "缺貨")):
                        status = "OUT_OF_STOCK"
                    elif "預購" in btn_text:
                        status = "PREORDER"
                    elif any(k in btn_text for k in ("購買", "搶購")):
                        status = "IN_STOCK"
                    else:
                        status = "OUT_OF_STOCK"
                    results.append(
                        make_result(
                            item_id=f"baha_{sn}",
                            platform="巴哈姆特商城",
                            name=title,
                            url=f"https://buy.gamer.com.tw/atmItem.php?sn={sn}",
                            status=status,
                            category=cat,
                            price=price,
                            bundle=is_bundle(title, cfg.get("bundle_keywords", [])),
                            note=btn_text,
                        )
                    )
            except Exception:
                continue

    return results


def check_pchome(
    session: requests.Session, cfg: Dict[str, Any], timeout: int
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    scanner = cfg.get("discovery_scanners", {}).get("pchome_keywords", {})
    if not scanner.get("enabled"):
        return results

    candidates: Dict[str, Dict[str, Any]] = {}
    for q in scanner.get("queries", []):
        kw = q["keyword"]
        url = (
            "https://ecshweb.pchome.com.tw/search/v4.3/all/results"
            f"?q={urllib.parse.quote(kw)}&page=1&sort=sale/dc"
        )
        try:
            r = session.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
            if is_waf_or_blocked(r.status_code, r.text):
                results.append(
                    make_result(
                        f"pchome_q_{kw}",
                        "PChome 24h",
                        f"搜尋 {kw}",
                        url,
                        "BLOCKED",
                        note=f"HTTP {r.status_code}",
                    )
                )
                continue
            data = r.json()
            for prod in data.get("Prods") or []:
                pid = prod.get("Id", "")
                name = prod.get("Name", "")
                price = prod.get("Price")
                if not pid or not name or pid in candidates:
                    continue
                if is_excluded(name, cfg.get("exclude_keywords", [])):
                    continue
                cat = classify_target(name)
                if not cat:
                    continue
                # 主機類過濾明顯低價配件（如低於 10000 元的非手把）
                if cat != "gta6_controller" and isinstance(price, (int, float)) and price < 10000:
                    continue
                candidates[pid] = {
                    "id": pid,
                    "name": name,
                    "price": int(price) if isinstance(price, (int, float)) else None,
                    "category": cat,
                }
        except Exception as exc:
            results.append(
                make_result(
                    f"pchome_q_{kw}",
                    "PChome 24h",
                    f"搜尋 {kw}",
                    url,
                    "ERROR",
                    note=str(exc)[:120],
                )
            )

    if not candidates:
        return results

    # 批次向 PChome 庫存按鈕 API 查詢真實 Qty 與 ButtonType
    pids = list(candidates.keys())
    btn_map: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(pids), 20):
        chunk = pids[i : i + 20]
        btn_url = (
            "https://ecapi-cdn.pchome.com.tw/ecshop/prodapi/v2/prod/button&id="
            + ",".join(chunk)
        )
        try:
            r = session.get(btn_url, headers=DEFAULT_HEADERS, timeout=timeout)
            if r.status_code == 200:
                for entry in r.json():
                    group_id = entry.get("Group") or entry.get("Id", "").rsplit("-", 1)[0]
                    btn_map[group_id] = entry
        except Exception:
            continue

    for pid, info in candidates.items():
        btn = btn_map.get(pid, {})
        btype = btn.get("ButtonType", "")
        qty = btn.get("Qty")
        sale_status = btn.get("SaleStatus")
        price_p = (btn.get("Price") or {}).get("P") or info["price"]

        if btype == "ForSale" and (qty is None or qty > 0) and sale_status == 1:
            status = "IN_STOCK"
        elif btype == "PreOrder":
            status = "PREORDER"
        else:
            status = "OUT_OF_STOCK"

        results.append(
            make_result(
                item_id=f"pchome_{pid}",
                platform="PChome 24h",
                name=info["name"],
                url=f"https://24h.pchome.com.tw/prod/{pid}",
                status=status,
                category=info["category"],
                price=int(price_p) if price_p else None,
                qty=qty,
                bundle=is_bundle(info["name"], cfg.get("bundle_keywords", [])),
                note=f"{btype or 'unknown'} / qty={qty}",
            )
        )

    return results


def check_tvgame(
    session: requests.Session, cfg: Dict[str, Any], timeout: int
) -> List[Dict[str, Any]]:
    """檢查普雷伊 (91APP) 商品頁，直接讀取 ServerRenderData 中的 SellingQty 精準庫存。"""
    results: List[Dict[str, Any]] = []
    section = cfg.get("discovery_scanners", {}).get("tvgame_direct_urls", {})
    if not section.get("enabled"):
        return results

    for item in section.get("items", []):
        url = item["url"]
        name = item["name"]
        item_id = item["id"]
        cat = item.get("category", "")
        try:
            r = session.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
            if r.status_code != 200 or (
                "SalePageIndexViewModel" not in r.text and is_waf_or_blocked(r.status_code, r.text)
            ):
                results.append(
                    make_result(
                        item_id,
                        "普雷伊",
                        name,
                        url,
                        "BLOCKED",
                        cat,
                        note=f"網站 WAF 攔截 (HTTP {r.status_code})，已略過不誤判",
                    )
                )
                continue

            text = r.text
            qty: Optional[int] = None
            qtys = [int(x) for x in re.findall(r'"SellingQty"\s*:\s*(\d+)', text)]
            if qtys:
                qty = sum(qtys)

            price: Optional[int] = None
            m_price = re.search(r'"Price"\s*:\s*(\d+(?:\.\d+)?)', text)
            if m_price:
                price = int(float(m_price.group(1)))

            is_coming_soon = bool(re.search(r'"IsComingSoon"\s*:\s*true', text, re.I))
            is_preorder = bool(re.search(r'"SalePageKindDef"\s*:\s*"PreOrder"', text, re.I))

            if qty is not None:
                if qty > 0 and not is_coming_soon:
                    status = "PREORDER" if is_preorder else "IN_STOCK"
                    note = f"庫存 {qty}"
                else:
                    status = "OUT_OF_STOCK"
                    note = "庫存 0" if not is_coming_soon else "尚未開賣"
            else:
                status = "OUT_OF_STOCK"
                note = "未讀到 SellingQty"

            results.append(
                make_result(
                    item_id=item_id,
                    platform="普雷伊",
                    name=name,
                    url=url,
                    status=status,
                    category=cat,
                    price=price,
                    qty=qty,
                    bundle=is_bundle(name, cfg.get("bundle_keywords", [])),
                    note=note,
                )
            )
        except Exception as exc:
            results.append(
                make_result(item_id, "普雷伊", name, url, "ERROR", cat, note=str(exc)[:120])
            )
    return results


def check_momo(
    session: requests.Session, cfg: Dict[str, Any], timeout: int
) -> List[Dict[str, Any]]:
    """檢查 momo 購物網商品直連頁，若遇 Akamai 403 誠實回報受防護不誤判。"""
    results: List[Dict[str, Any]] = []
    section = cfg.get("discovery_scanners", {}).get("momo_direct_urls", {})
    if not section.get("enabled"):
        return results

    momo_headers = dict(DEFAULT_HEADERS)
    momo_headers["Referer"] = "https://www.momoshop.com.tw/"

    for item in section.get("items", []):
        url = item["url"]
        name = item["name"]
        item_id = item["id"]
        cat = item.get("category", "")
        try:
            r = session.get(url, headers=momo_headers, timeout=timeout)
            if is_waf_or_blocked(r.status_code, r.text):
                # 嘗試手機版直連端點一次
                m_code = re.search(r"i_code=([A-Za-z0-9]+)", url)
                if m_code:
                    mob_url = f"https://m.momoshop.com.tw/goods.momo?i_code={m_code.group(1)}"
                    mob_headers = dict(momo_headers)
                    mob_headers["User-Agent"] = (
                        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
                    )
                    r = session.get(mob_url, headers=mob_headers, timeout=timeout)

            if is_waf_or_blocked(r.status_code, r.text):
                results.append(
                    make_result(
                        item_id,
                        "momo 購物網",
                        name,
                        url,
                        "BLOCKED",
                        cat,
                        note=f"momo 防機器人攔截 (HTTP {r.status_code})，已略過不誤判",
                    )
                )
                continue

            text = r.text
            price = None
            for pat in (
                r'"price"\s*:\s*"?([\d,]+)"?',
                r'class="seoPrice"[^>]*>([\d,]+)',
                r"NT\$\s*([\d,]+)",
            ):
                m_p = re.search(pat, text)
                if m_p:
                    price = parse_price(m_p.group(1))
                    if price:
                        break

            if any(k in text for k in ("售完補貨中", "商品已售完", "缺貨中", "貨到通知", "補貨通知")):
                status = "OUT_OF_STOCK"
                note = "售完/缺貨"
            elif any(k in text for k in ("立即預購", "預購中", "登記預購")):
                status = "PREORDER"
                note = "預購"
            elif any(k in text for k in ("加入購物車", "直接購買", "立即購買")):
                status = "IN_STOCK"
                note = "可購買"
            else:
                status = "OUT_OF_STOCK"
                note = "未見可購買標記"

            results.append(
                make_result(
                    item_id=item_id,
                    platform="momo 購物網",
                    name=name,
                    url=url,
                    status=status,
                    category=cat,
                    price=price,
                    bundle=is_bundle(name, cfg.get("bundle_keywords", [])),
                    note=note,
                )
            )
        except Exception as exc:
            results.append(
                make_result(item_id, "momo 購物網", name, url, "ERROR", cat, note=str(exc)[:120])
            )
    return results


def send_telegram(message: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[提示] 未設定 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID，跳過 Telegram 推播。")
        return False
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        r = requests.post(
            api_url,
            json={
                "chat_id": chat_id,
                "text": message,
                "disable_web_page_preview": False,
            },
            timeout=15,
        )
        if r.status_code == 200:
            print("[Telegram] 推播成功！")
            return True
        print(f"[Telegram 錯誤] HTTP {r.status_code}: {r.text[:200]}")
        return False
    except Exception as exc:
        print(f"[Telegram 例外] {exc}")
        return False


def should_notify(
    item: Dict[str, Any], prev: Optional[Dict[str, Any]], settings: Dict[str, Any]
) -> Optional[str]:
    status = item["status"]
    if status == "PREORDER" and not settings.get("notify_on_preorder", False):
        return None
    if status not in ("IN_STOCK", "PREORDER"):
        return None
    if item["bundle"] and not settings.get("notify_bundles", False):
        return None
    max_price = (settings.get("max_prices") or {}).get(item["category"])
    if max_price and item["price"] and item["price"] > max_price:
        return None

    prev_status = (prev or {}).get("status")
    prev_price = (prev or {}).get("price")

    if status == "IN_STOCK" and settings.get("notify_on_in_stock", True):
        if prev_status != "IN_STOCK":
            return "現貨開賣"
    if status == "PREORDER" and settings.get("notify_on_preorder", False):
        if prev_status != "PREORDER":
            return "開放預購"
    if (
        settings.get("notify_on_price_drop", True)
        and status == "IN_STOCK"
        and prev_price
        and item["price"]
        and item["price"] < prev_price
    ):
        return f"現貨降價 ({prev_price:,} -> {item['price']:,})"
    return None


def filter_skip_reason(item: Dict[str, Any], settings: Dict[str, Any]) -> Optional[str]:
    if item["bundle"] and not settings.get("notify_bundles", False):
        return "綁片/同捆組"
    max_price = (settings.get("max_prices") or {}).get(item["category"])
    if max_price and item["price"] and item["price"] > max_price:
        return f"高於上限 NT${max_price:,}"
    return None


def status_label(status: str) -> str:
    return {
        "IN_STOCK": "有貨!",
        "PREORDER": "預購!",
        "OUT_OF_STOCK": "缺貨",
        "BLOCKED": "受防護/略過",
        "ERROR": "錯誤",
    }.get(status, status)


def run_once(cfg: Dict[str, Any], force_notify: bool = False) -> List[Dict[str, Any]]:
    timeout = cfg.get("settings", {}).get("request_timeout_seconds", 15)
    checkers = [
        ("Sony Store 台灣官網", check_sony_category),
        ("宏碁遊戲", check_acergaming),
        ("巴哈姆特商城", check_bahamut),
        ("PChome 24h", check_pchome),
        ("momo 購物網", check_momo),
        ("普雷伊", check_tvgame),
    ]

    def _run_checker(label: str, fn: Any) -> List[Dict[str, Any]]:
        with requests.Session() as session:
            try:
                return fn(session, cfg, timeout)
            except Exception as exc:
                print(f"[警告] {label} 檢查器發生例外：{exc}")
                return []

    all_items: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=len(checkers)) as pool:
        futures = [pool.submit(_run_checker, label, fn) for label, fn in checkers]
        for fut in futures:
            all_items.extend(fut.result())

    state = load_json(STATE_PATH, {})
    meta = state.get("_meta") if isinstance(state.get("_meta"), dict) else {}
    settings = cfg.get("settings", {})
    alerts: List[str] = []

    print(f"\n===== 巡檢時間: {now_tw_str()} (共 {len(all_items)} 筆) =====")
    for item in all_items:
        tag = status_label(item["status"])
        price_str = f"NT${item['price']:,}" if item["price"] else "價格未知"
        bundle_tag = " [綁片/同捆]" if item["bundle"] else ""
        note_str = f" ({item['note']})" if item["note"] else ""
        print(f"[{tag}] {item['platform']} - {item['name']}{bundle_tag} | {price_str}{note_str}")

        prev = state.get(item["id"])
        reason = should_notify(item, prev, settings)
        if reason:
            alerts.append(
                f"🔥 【{item['platform']}】{reason}\n"
                f"📦 {item['name']}{bundle_tag}\n"
                f"💰 {price_str}"
                + (f"（庫存：{item['qty']}）" if item["qty"] is not None else "")
                + f"\n🔗 {item['url']}"
            )

        # 只在成功取得狀態時更新記憶，避免暫時錯誤洗掉上次狀態
        if item["status"] in ("IN_STOCK", "PREORDER", "OUT_OF_STOCK"):
            state[item["id"]] = {
                "status": item["status"],
                "price": item["price"],
                "updated_at": item["checked_at"],
            }

    heartbeat_min = int(settings.get("heartbeat_interval_minutes") or 0)
    hb_label = (
        f"{heartbeat_min // 60} 小時"
        if heartbeat_min > 0 and heartbeat_min % 60 == 0
        else f"{heartbeat_min} 分鐘"
    )
    now_ts = int(time.time())
    last_hb_ts = int(meta.get("last_heartbeat_ts") or 0)
    should_heartbeat = (
        heartbeat_min > 0
        and not alerts
        and not force_notify
        and (now_ts - last_hb_ts) >= heartbeat_min * 60
    )

    if alerts:
        msg = "🎮 PS5 / GTA6 手把現貨通知！\n\n" + "\n\n".join(alerts)
        if send_telegram(msg):
            meta["last_heartbeat_ts"] = now_ts
    elif force_notify:
        in_stock_items = [x for x in all_items if x["status"] == "IN_STOCK"]
        eligible = []
        filtered = []
        for x in in_stock_items:
            skip = filter_skip_reason(x, settings)
            p_str = f"NT${x['price']:,}" if x["price"] else "價格未知"
            q_str = f"（庫存 {x['qty']}）" if x["qty"] is not None else ""
            if skip:
                filtered.append(
                    f"• 【{x['platform']}】{x['name']}\n  {p_str}{q_str}（已過濾：{skip}）\n  {x['url']}"
                )
            else:
                eligible.append(
                    f"• 【{x['platform']}】{x['name']}\n  {p_str}{q_str}\n  {x['url']}"
                )

        lines = [
            f"✅ PS5 監控測試通知 ({now_tw_str()})",
            f"本次巡檢 {len(all_items)} 筆（僅通知可買現貨，已開啟每 {hb_label} 報平安）",
        ]
        if eligible:
            lines.append(f"\n🔥 符合條件的現貨（{len(eligible)} 筆）：")
            lines.extend(eligible[:8])
        else:
            lines.append("\n目前尚無符合原價／非綁片條件的現貨（各平台一補貨會立即通知）。")

        if filtered:
            lines.append(f"\nℹ️ 其他平台有貨但已自動過濾（{len(filtered)} 筆，平常不會吵你）：")
            lines.extend(filtered[:6])

        if send_telegram("\n".join(lines)):
            meta["last_heartbeat_ts"] = now_ts
    elif should_heartbeat:
        ok_platforms = sorted({
            x["platform"]
            for x in all_items
            if x["status"] in ("IN_STOCK", "PREORDER", "OUT_OF_STOCK")
        })
        blocked_platforms = sorted({
            x["platform"] for x in all_items if x["status"] == "BLOCKED"
        })
        eligible_cnt = sum(
            1
            for x in all_items
            if x["status"] == "IN_STOCK" and not filter_skip_reason(x, settings)
        )
        hb_lines = [
            f"💚 PS5 雲端監控每 {hb_label} 報平安 ({now_tw_str()})",
            f"✅ 運作正常（共巡檢 {len(all_items)} 筆，每 30 秒掃描中）",
            f"• 正常抓貨：{' / '.join(ok_platforms) if ok_platforms else '無'}",
        ]
        if blocked_platforms:
            hb_lines.append(f"• 防護略過：{' / '.join(blocked_platforms)}")
        hb_lines.append(f"• 符合條件可買現貨：{eligible_cnt} 筆（一有補貨會立刻單獨推播！）")
        if send_telegram("\n".join(hb_lines)):
            meta["last_heartbeat_ts"] = now_ts

    state["_meta"] = meta
    save_json(STATE_PATH, state)
    save_json(
        REPORT_DIR / "latest_report.json",
        {"checked_at": now_tw_str(), "count": len(all_items), "items": all_items},
    )

    return all_items


def main() -> int:
    load_dotenv(BASE_DIR / ".env")
    parser = argparse.ArgumentParser(description="PS5 / GTA6 手把跨平台庫存監控")
    parser.add_argument("--rounds", type=int, default=1, help="連續巡檢輪數（例如 GitHub Actions 跑 8 輪）")
    parser.add_argument("--interval", type=int, default=None, help="每輪間隔秒數（預設讀 config.json）")
    parser.add_argument(
        "--max-seconds",
        type=int,
        default=0,
        help="本次執行總時間上限秒數（0 表示不限；達上限提前結束以確保 cache 正確寫回）",
    )
    parser.add_argument("--daemon", action="store_true", help="無限背景常駐循環模式")
    parser.add_argument("--test-notify", action="store_true", help="即使無補貨也發一則測試 Telegram 通知")
    args = parser.parse_args()

    cfg = load_json(CONFIG_PATH, {})
    interval = args.interval or cfg.get("settings", {}).get("poll_interval_seconds", 30)

    if args.daemon:
        print(f"啟動常駐監控模式，每 {interval} 秒掃描一次（按 Ctrl+C 停止）...")
        while True:
            run_once(cfg, force_notify=False)
            time.sleep(interval)
    else:
        start_mono = time.monotonic()
        for i in range(1, args.rounds + 1):
            if args.rounds > 1:
                print(f"\n--- 第 {i}/{args.rounds} 輪 ---")
            run_once(cfg, force_notify=(args.test_notify and i == 1))
            if i < args.rounds:
                elapsed = time.monotonic() - start_mono
                if args.max_seconds > 0 and elapsed + interval >= args.max_seconds:
                    print(
                        f"\n[安全收尾] 已執行 {elapsed:.1f} 秒（上限 {args.max_seconds} 秒），提前結束剩餘輪次以確保狀態快取儲存。"
                    )
                    break
                time.sleep(interval)

    return 0


if __name__ == "__main__":
    sys.exit(main())
