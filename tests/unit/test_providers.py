from core.providers import CATALOGUE, SLOTS


def test_the_catalogue_covers_every_slot():
    assert set(CATALOGUE) == set(SLOTS)
    for slot, providers in CATALOGUE.items():
        assert providers, slot
        for name, spec in providers.items():
            assert spec["field"] in ("model", "voice_id"), (slot, name)
            assert spec["options"], (slot, name)
            assert spec["label"], (slot, name)
