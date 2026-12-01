import os
import asyncio
import logging
import aiohttp
import xml.etree.ElementTree as ET

FEED_URL = os.getenv("FEED_URL")


async def load_catalog():
    if not FEED_URL:
        raise ValueError("FEED_URL is not configured")

    timeout = aiohttp.ClientTimeout(total=120)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(FEED_URL) as response:
            response.raise_for_status()
            data = await response.read()

    root = ET.fromstring(data)

    logging.info("XML root: %s", root.tag)
    logging.info("XML size: %s bytes", len(data))
    logging.info("XML tags: %s", sorted({el.tag for el in root.iter()})[:100])
    logging.info("Offers found: %s", len(root.findall(".//offer")))

    products = []

    for offer in root.findall(".//offer"):
        sizes = []

        for param in offer.findall("param"):
            name = param.get("name", "").lower()

            if name in ("розмір", "размер", "size"):
                sizes.append(param.text or "")

        product = {
            "id": offer.get("id", ""),
            "group_id": offer.get("group_id", ""),
            "name": offer.findtext("name", ""),
            "price": offer.findtext("price", ""),
            "currency": offer.findtext("currencyId", "UAH"),
            "available": offer.get("available", "").lower() == "true",
            "pictures": [
                p.text for p in offer.findall("picture")
                if p.text
            ],
            "description": offer.findtext("description", ""),
            "category_id": offer.findtext("categoryId", ""),
            "sizes": sizes,
            "vendor_code": offer.findtext("vendorCode", "")
        }

        products.append(product)

    logging.info("Catalog loaded: %s offers", len(products))
    return products


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(load_catalog())
