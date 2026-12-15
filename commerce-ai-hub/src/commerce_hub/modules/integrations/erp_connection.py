"""One explicit ERP identity for transport, facts, profiles and data provenance."""
from urllib.parse import urlsplit
from commerce_hub.foundation.errors import HubError

TEACHING_BASE = 'https://47.107.76.124/lingxing-erp'
OWN_BASE = 'http://127.0.0.1:8020/lingxing-erp'


def connection_id(settings):
    return getattr(settings, 'erp_connection_id', 'TEACHING_ERP')


def own_erp(settings):
    return connection_id(settings) != 'TEACHING_ERP'


def erp_system(settings, suffix=''):
    return connection_id(settings) + ('_'+suffix if suffix else '')


def dataset_kind(settings):
    return 'USER_MAINTAINED' if own_erp(settings) else 'SYNTHETIC_TEACHING'


def approved_profile(profile):
    return (profile.get('approvedBy') == 'USER_2026-11-15'
            if profile.get('connectionId') else profile.get('approvedBy') == 'USER_2026-11-13')


def endpoint(settings):
    base = settings.erp_base_url.rstrip('/')
    expected = OWN_BASE if own_erp(settings) else TEACHING_BASE
    if base != expected:
        raise HubError('ERP_ENDPOINT_DENIED', 409)
    return base


def check_profile_connection(profile, me):
    expected = profile.get('connectionId')
    if expected and me.get('connectionId') != expected:
        raise HubError('ERP_CONNECTION_MISMATCH', 409)
