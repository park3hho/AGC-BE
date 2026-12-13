from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "product" ADD "source_country" VARCHAR(2) NOT NULL DEFAULT 'CN';
        ALTER TABLE "product" ADD "source_platform" VARCHAR(20) NOT NULL DEFAULT 'taobao';
        COMMENT ON COLUMN "product"."source_country" IS '구매 국가 코드 CN·US·JP (core/source_config.py), 기본 CN';
        COMMENT ON COLUMN "product"."source_platform" IS '구매 플랫폼 코드 taobao·amazon·rakuten·other, 기본 taobao';
        CREATE INDEX IF NOT EXISTS "idx_product_source__3f9a1c" ON "product" ("source_country", "source_platform");"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP INDEX IF EXISTS "idx_product_source__3f9a1c";
        ALTER TABLE "product" DROP COLUMN "source_country";
        ALTER TABLE "product" DROP COLUMN "source_platform";"""