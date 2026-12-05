
import os
import asyncio
import logging
import aiohttp
import xml.etree.ElementTree as ET
import time

FEED_URL = os.getenv("FEED_URL")
CACHE_TTL = 300
_catalog_cache = None
_cache_time = 0
_cache_lock = asyncio.Lock()


async def _fetch_catalog():
    if not FEED_URL:
        raise ValueError("FEED_URL is not configured")

    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(FEED_URL) as response:
            response.raise_for_status()
            data = await response.read()

    root = ET.fromstring(data)
    products = []

    for item in root.findall(".//item"):
        if not products:
            logging.info("FULL XML ITEM: %r", ET.tostring(item, encoding="unicode"))

        sizes = []

        for param in item.findall("param"):
            name = param.get("name", "").lower().strip()

            if len(products) < 5:
                logging.info("CRM PARAM: %s | %s", param.attrib, param.text)

            if name in ("розмір", "размер", "size"):
                if param.text:
                    sizes.append(param.text.strip())

        product = {
            "id": item.get("id", "") or item.findtext("barcode", ""),
            "group_id": item.get("group_id", ""),
            "name": item.findtext("name", ""),
            "price": item.findtext("priceuah", ""),
            "currency": "UAH",
            "available": item.findtext("available", ""),
            "quantity": item.findtext("quantity_in_stock", "0"),
            "pictures": [
                p.text.strip()
                for p in item.findall("image")
                if p.text and p.text.strip()
            ],
            "description": item.findtext("description", ""),
            "category_id": item.findtext("categoryId", ""),
            "sizes": sizes,
            "vendor_code": item.findtext("vendorCode", "")
        }
        if len(products) < 5:
            logging.info("CRM DESCRIPTION: %s", product["description"])
        products.append(product)

    grouped = {}

    for p in products:
        if p["available"].strip().lower() != "true":
            continue

        try:
            if int(p["quantity"]) <= 0:
                continue
        except (ValueError, TypeError):
            continue

        key = (
            p["group_id"] or p["id"] or p["vendor_code"] or p["name"],
            p["price"]
        )

        if key not in grouped:
            grouped[key] = p.copy()
            grouped[key]["sizes"] = []
            grouped[key]["size_stock"] = {}

            name = p["name"].strip()

            for size in p["sizes"]:
                if name.endswith(" " + size):
                    name = name[:-len(size)].strip()
                    break

            grouped[key]["name"] = name

        for size in p["sizes"]:
            grouped[key]["size_stock"][size] = grouped[key]["size_stock"].get(size, 0) + int(p["quantity"])
            if size not in grouped[key]["sizes"]:
                grouped[key]["sizes"].append(size)

    result = list(grouped.values())

    logging.info("Grouped catalog: %s models", len(result))

    return result


async def load_catalog(force=False):
    global _catalog_cache, _cache_time

    async with _cache_lock:
        if _catalog_cache is not None and not force:
            if time.monotonic() - _cache_time < CACHE_TTL:
                return _catalog_cache

        _catalog_cache = await _fetch_catalog()
        _cache_time = time.monotonic()

        return _catalog_cache


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(load_catalog())
