from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "carrier" VARCHAR(40);
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "hbl" VARCHAR(60);
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "shipped_at" TIMESTAMPTZ;
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "delivered_at" TIMESTAMPTZ;
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "customs_status" VARCHAR(40);
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "customs_checked_at" TIMESTAMPTZ;
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "customs_cleared_at" TIMESTAMPTZ;
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "kr_courier" VARCHAR(20);
        ALTER TABLE "us_purchase" ADD COLUMN IF NOT EXISTS "kr_tracking_no" VARCHAR(60);
        COMMENT ON COLUMN "us_purchase"."carrier" IS '아마존 Track package 의 배송사 (Apex·ECMS · Hanjin · UPS 등) (2026-12-19)';
        COMMENT ON COLUMN "us_purchase"."hbl" IS 'UNI-PASS 에서 조회된 H B/L — 수입신고 B/L. 비면 tracking_no 로 조회';
        COMMENT ON COLUMN "us_purchase"."kr_tracking_no" IS '국내 택배 송장 (ECMS→롯데·우체국, 한진 등) — 들어오면 국내 배송 기록 · 마켓 발송처리';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "carrier";
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "hbl";
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "shipped_at";
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "delivered_at";
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "customs_status";
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "customs_checked_at";
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "customs_cleared_at";
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "kr_courier";
        ALTER TABLE "us_purchase" DROP COLUMN IF EXISTS "kr_tracking_no";"""
