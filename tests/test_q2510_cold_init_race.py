from hx import devin, host, usage
from hx.__main__ import main


def test_cold_init_target_becomes_live_before_write(tmp_path, monkeypatch):
    monkeypatch.setenv('HX_STATE_DIR', str(tmp_path))
    monkeypatch.setattr(usage, 'load_policy', lambda: {'team_prefix': 'dev-', 'lead_role': 'lead', 'team_v1': {'devin2': {'kind': 'devin', 'parent': 'sol2', 'pod': '2'}}})
    target = tmp_path / 'dev-devin2'
    target.mkdir()
    config = target / 'config.json'
    rules = target / devin.PANE_RULES_FILE
    config.write_bytes(b'existing provider setup')
    rules.write_text('existing pane rules', encoding='utf-8')
    live = {}
    class Roster:
        def team(self, prefix):
            return dict(live)
    monkeypatch.setattr(host, 'detect', lambda: Roster())
    original = devin.pane_config_template
    def template_after_seat_starts():
        live['dev-devin2'] = {'name': 'dev-devin2', 'team': 'dev', 'role': 'devin2', 'kind': 'devin', 'address': 't15', 'process_mode': 'local'}
        return original()
    monkeypatch.setattr(devin, 'pane_config_template', template_after_seat_starts)
    result = main(['devin-rules', 'init', 'dev-devin2'])
    assert (result, config.read_bytes(), rules.read_text(encoding='utf-8')) == (1, b'existing provider setup', 'existing pane rules')
