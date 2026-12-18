from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "price_survey" ADD COLUMN IF NOT EXISTS "priority" SMALLINT NOT NULL DEFAULT 1;
        ALTER TABLE "price_survey" ADD COLUMN IF NOT EXISTS "source_platform" VARCHAR(20);
        ALTER TABLE "price_survey" ADD COLUMN IF NOT EXISTS "shop_name" VARCHAR(200);
        COMMENT ON COLUMN "price_survey"."priority" IS '매입 링크 우선순위 — 1 = 지금 사는 곳, 2·3 = 차순위';
        ALTER TABLE "brand_registry" ADD COLUMN IF NOT EXISTS "origin" VARCHAR(10) NOT NULL DEFAULT 'coupang';
        COMMENT ON COLUMN "brand_registry"."origin" IS 'coupang = 쿠팡 브랜드 신청 때문에 넣음 · auto = 상세페이지 브랜드 글에서 자동 생성';
        ALTER TABLE "product" ADD COLUMN IF NOT EXISTS "brand_id" INT REFERENCES "brand_registry" ("id") ON DELETE SET NULL;
        CREATE INDEX IF NOT EXISTS "idx_product_brand_id" ON "product" ("brand_id");
        ALTER TABLE "product_option" ADD COLUMN IF NOT EXISTS "last_cost" DECIMAL(12,2);
        ALTER TABLE "product_option" ADD COLUMN IF NOT EXISTS "last_cost_currency" VARCHAR(3);
        ALTER TABLE "product_option" ADD COLUMN IF NOT EXISTS "last_cost_at" TIMESTAMPTZ;
        ALTER TABLE "product_option" ADD COLUMN IF NOT EXISTS "last_purchase_id" INT;
        COMMENT ON COLUMN "product_option"."last_cost" IS '최근 실매입가 (1단위) — 구매 기록에서 자동';
        CREATE TABLE IF NOT EXISTS "listing_block" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updated_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "platform" VARCHAR(20) NOT NULL,
            "option_key" VARCHAR(60),
            "reason" VARCHAR(100) NOT NULL,
            "detail" TEXT,
            "source" VARCHAR(20) NOT NULL,
            "seen_at" TIMESTAMPTZ,
            "product_id" INT NOT NULL REFERENCES "product" ("id") ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS "idx_listing_block_product" ON "listing_block" ("product_id", "platform");
        COMMENT ON TABLE "listing_block" IS '판매처 등록 제외 사유 — 등록 스크립트·장부가 남긴 판정 (제품 × 판매처)';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP TABLE IF EXISTS "listing_block";
        ALTER TABLE "product_option" DROP COLUMN IF EXISTS "last_purchase_id";
        ALTER TABLE "product_option" DROP COLUMN IF EXISTS "last_cost_at";
        ALTER TABLE "product_option" DROP COLUMN IF EXISTS "last_cost_currency";
        ALTER TABLE "product_option" DROP COLUMN IF EXISTS "last_cost";
        ALTER TABLE "product" DROP COLUMN IF EXISTS "brand_id";
        ALTER TABLE "brand_registry" DROP COLUMN IF EXISTS "origin";
        ALTER TABLE "price_survey" DROP COLUMN IF EXISTS "shop_name";
        ALTER TABLE "price_survey" DROP COLUMN IF EXISTS "source_platform";
        ALTER TABLE "price_survey" DROP COLUMN IF EXISTS "priority";"""
