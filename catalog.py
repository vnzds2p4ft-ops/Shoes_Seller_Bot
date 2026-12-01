
import os
import asyncio
import logging
import aiohttp
import xml.etree.ElementTree as ET

FEED_URL = os.getenv("FEED_URL")


async def load_catalog():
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
        sizes = []

        for param in item.findall("param"):
            name = param.get("name", "").lower().strip()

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

        products.append(product)
    for p in products[:15]:
        logging.info(
            "GROUP TEST: %s | group=%s | code=%s | sizes=%s | available=%s | qty=%s",
            p["name"],
            p["group_id"],
            p["vendor_code"],
            p["sizes"],
            p["available"],
            p["quantity"]
        )
    logging.info("Catalog loaded: %s items", len(products))

    return products


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(load_catalog())
