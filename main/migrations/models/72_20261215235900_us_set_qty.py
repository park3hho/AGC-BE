from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "product_option" ADD "set_qty" SMALLINT;
        COMMENT ON COLUMN "product_option"."set_qty" IS '미국 상품 기본 판매 단위 세트 수량 N (개당 원가 25,000원 기준, 2026-12-15)';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "product_option" DROP COLUMN "set_qty";"""
