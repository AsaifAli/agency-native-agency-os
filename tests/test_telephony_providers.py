import pytest

from app.telephony.providers.base import (
    CallRequest,
    MockTelephonyProvider,
    ProviderNotConfigured,
    UnconfiguredTelephonyProvider,
)


def _request(**overrides):
    values = {
        "call_id": "call-123",
        "destination": "+919999999999",
        "caller_id": "+918888888888",
        "purpose": "Requested discovery callback",
        "callback_url": "https://agency.example.test/callback",
    }
    values.update(overrides)
    return CallRequest(**values)


def test_unconfigured_telephony_provider_fails_closed():
    with pytest.raises(ProviderNotConfigured, match="no call was placed"):
        UnconfiguredTelephonyProvider().place_call(_request())


def test_mock_telephony_provider_is_idempotent_and_never_places_a_real_call():
    provider = MockTelephonyProvider()
    first = provider.place_call(_request())
    second = provider.place_call(_request())

    assert first == second
    assert first.provider == "mock_telephony"
    assert first.accepted is True
    assert first.provider_call_id.startswith("mock-call-")


def test_mock_telephony_provider_rejects_call_id_reuse_with_different_payload():
    provider = MockTelephonyProvider()
    provider.place_call(_request())
    with pytest.raises(ValueError, match="different call"):
        provider.place_call(_request(destination="+917777777777"))
