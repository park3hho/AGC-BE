from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "product_option" ADD "price_usd" DECIMAL(12,2);
        ALTER TABLE "product_option" ADD "ship_usd" DECIMAL(12,2);
        ALTER TABLE "price_survey_price" ADD "price_usd" DECIMAL(12,2);
        ALTER TABLE "price_survey_price" ADD "ship_usd" DECIMAL(12,2);
        ALTER TABLE "exchange_rate" ADD "usd_krw" DECIMAL(12,4);
        ALTER TABLE "exchange_rate" ADD "usd_source" VARCHAR(50);
        ALTER TABLE "exchange_rate" ADD "jpy100_krw" DECIMAL(12,4);
        ALTER TABLE "exchange_rate" ADD "jpy_source" VARCHAR(50);
        ALTER TABLE "shop_sale_price" ADD "cost_usd" DECIMAL(12,2);
        COMMENT ON COLUMN "product_option"."price_usd" IS '달러 기준 상품가 (미국 상품, 2026-12-13)';
        COMMENT ON COLUMN "product_option"."ship_usd" IS '아마존 한국행 배송비 달러, 상품 1개 기준';
        COMMENT ON COLUMN "exchange_rate"."usd_krw" IS '1달러당 원 (하나은행 고시)';
        COMMENT ON COLUMN "exchange_rate"."jpy100_krw" IS '100엔당 원 (하나은행 고시 표기, 1엔 기준 아님)';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "shop_sale_price" DROP COLUMN "cost_usd";
        ALTER TABLE "exchange_rate" DROP COLUMN "jpy_source";
        ALTER TABLE "exchange_rate" DROP COLUMN "jpy100_krw";
        ALTER TABLE "exchange_rate" DROP COLUMN "usd_source";
        ALTER TABLE "exchange_rate" DROP COLUMN "usd_krw";
        ALTER TABLE "price_survey_price" DROP COLUMN "ship_usd";
        ALTER TABLE "price_survey_price" DROP COLUMN "price_usd";
        ALTER TABLE "product_option" DROP COLUMN "ship_usd";
        ALTER TABLE "product_option" DROP COLUMN "price_usd";"""