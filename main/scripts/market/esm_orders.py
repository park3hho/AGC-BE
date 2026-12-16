"""G마켓·옥션 주문 엑셀 가져오기 (ESM PLUS 신규주문 관리 > 엑셀 다운로드).
사용: docker exec -e PYTHONPATH=/app agc_app python scripts/market/esm_orders.py <파일> --site=gmarket|auction [--screen=new|ready|shipped|delivered|decided] [--dry]
"""
import asyncio
import sys

from tortoise import Tortoise

from database import TORTOISE_ORM
from services.order import esm_orders


async def main(argv):
    path = next((a for a in argv if not a.startswith("--")), None)
    if not path:
        print(__doc__)
        return
    site = next((a.split("=")[1] for a in argv if a.startswith("--site=")), None)
    screen = next((a.split("=")[1] for a in argv if a.startswith("--screen=")), "new")
    await Tortoise.init(config=TORTOISE_ORM)
    try:
        print(await esm_orders.import_file(path, site, screen, dry="--dry" in argv))
    finally:
        await Tortoise.close_connections()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
