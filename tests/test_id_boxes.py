"""Every box that asks for a vendor's id says where to find it: an id is not something a person knows by heart."""
from app.automations import tools
from app.connectors.registry import registry


def test_every_id_box_has_words_beside_it():
    boxes = [(platform, field) for platform in registry.platforms() for field in registry.get(platform).credential_fields]
    boxes += [(tool.name, field) for tool in tools.TOOLS.values() for field in tool.fields]
    ids = [(owner, field) for owner, field in boxes if field.key.endswith("_id")]
    assert len(ids) > 30
    assert [(owner, field.key) for owner, field in ids if len(field.hint) < 20] == []
