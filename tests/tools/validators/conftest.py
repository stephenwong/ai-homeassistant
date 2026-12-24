"""Shared fixtures for the validator tests."""

import pytest


@pytest.fixture(
    params=["automations.yaml", "automations/hall.yaml", "packages/hall.yaml"]
)
def broken_automation(request, tmp_path):
    """Write the same broken automation in one of the three usual places."""
    layouts = {
        "automations.yaml": ("automation: !include automations.yaml\n", ""),
        "automations/hall.yaml": (
            "automation: !include_dir_merge_list automations/\n",
            "",
        ),
        "packages/hall.yaml": (
            "homeassistant:\n  packages: !include_dir_named packages\n",
            "automation:\n",
        ),
    }
    configuration, prefix = layouts[request.param]
    (tmp_path / "configuration.yaml").write_text(configuration)
    path = tmp_path / request.param
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        f"{prefix}- alias: Hall\n"
        "  triggers:\n  - trigger: state\n    entity_id: input_boolean.nope\n"
        "  conditions:\n  - \"{{ is_state('sun.sun', 'up' }\"\n"
        "  actions:\n  - action: light..turn_on\n"
    )
    return tmp_path, request.param
