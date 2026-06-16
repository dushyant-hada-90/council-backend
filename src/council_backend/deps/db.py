"""Supabase admin client singleton.
Provides service-role DB access to repos and auth verification.
Configured from settings.supabase_url and service_role_key.
"""

from functools import lru_cache

from supabase import Client, create_client

from council_backend.settings import get_settings


@lru_cache
def get_supabase() -> Client:
    settings = get_settings()
    return create_client(settings.supabase_url, settings.supabase_service_role_key)
