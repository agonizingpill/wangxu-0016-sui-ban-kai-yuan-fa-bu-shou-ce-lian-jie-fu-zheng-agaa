"""Point config at throwaway values so domain modules import without services."""
import os

os.environ.setdefault("DATABASE_URL", "postgresql://unused@127.0.0.1:1/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:1/0")
os.environ.setdefault("PROJECT_ID", "wangxu-0016")
os.environ.setdefault("JWT_SECRET", "integration-test-secret-with-32-plus-chars")
