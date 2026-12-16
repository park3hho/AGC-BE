from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        CREATE TABLE IF NOT EXISTS "brand_registry" (
            "id" SERIAL NOT NULL PRIMARY KEY,
            "created_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updated_at" TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "name_ko" VARCHAR(100) NOT NULL UNIQUE,
            "name_zh" VARCHAR(100),
            "name_en" VARCHAR(100),
            "product_count" INT,
            "tm_office" VARCHAR(10),
            "tm_app_no" VARCHAR(60),
            "tm_reg_no" VARCHAR(60),
            "tm_class" VARCHAR(60),
            "tm_owner" VARCHAR(200),
            "tm_status" VARCHAR(10) NOT NULL DEFAULT '조회전',
            "tm_source_url" TEXT,
            "tm_checked_at" TIMESTAMPTZ,
            "official_site_url" TEXT,
            "logo_path" TEXT,
            "photo1_path" TEXT,
            "photo2_path" TEXT,
            "coupang_brand_id" VARCHAR(30),
            "coupang_status" VARCHAR(10) NOT NULL DEFAULT '미신청',
            "coupang_applied_at" TIMESTAMPTZ,
            "coupang_note" TEXT,
            "memo" TEXT,
            "deleted_at" TIMESTAMPTZ
        );
        COMMENT ON TABLE "brand_registry" IS '브랜드 · 상표 관리 (쿠팡 브랜드 신청용 상표 출원번호 · 쿠팡 브랜드 ID · 상태)';"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP TABLE IF EXISTS "brand_registry";"""
