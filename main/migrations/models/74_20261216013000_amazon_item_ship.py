from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "product_option" ADD "item_ship_usd" DECIMAL(8,2);
        ALTER TABLE "product_option" ADD "item_ship_src" VARCHAR(10);
        COMMENT ON COLUMN "product_option"."item_ship_usd" IS '아마존 개당 운임 $ (미국 상품만) — 1개 주문 배송비 − 주문당 기본료, 없으면 무게 추정';
        COMMENT ON COLUMN "product_option"."item_ship_src" IS 'amazon (1개 주문 배송비에서) · estimate (무게 추정식) · manual';
        ALTER TABLE "overseas_ship_rule" ADD "est_item_base_usd" DECIMAL(8,2);
        ALTER TABLE "overseas_ship_rule" ADD "est_per_lb_usd" DECIMAL(8,2);
        UPDATE "overseas_ship_rule" SET "est_item_base_usd" = 2.46, "est_per_lb_usd" = 1.10 WHERE "key" = 'amazon_us_kr';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "overseas_ship_rule" DROP COLUMN "est_per_lb_usd";
        ALTER TABLE "overseas_ship_rule" DROP COLUMN "est_item_base_usd";
        ALTER TABLE "product_option" DROP COLUMN "item_ship_src";
        ALTER TABLE "product_option" DROP COLUMN "item_ship_usd";"""
