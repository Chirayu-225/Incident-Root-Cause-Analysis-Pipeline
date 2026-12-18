import sqlite3

from rca.leakcheck import leak_terms, scan


def test_samples_are_clean(samples):
    terms = leak_terms()
    for path in samples.values():
        assert scan(path, terms) == [], path


def test_leak_is_detected(samples, tmp_path):
    leaky = tmp_path / "leaky.db"
    leaky.write_bytes(samples["sample_01"].read_bytes())
    conn = sqlite3.connect(leaky)
    conn.execute("INSERT INTO logs VALUES (1, 'api-service', 'INFO', 'fault injected: slow_db_query', NULL, NULL)")
    conn.commit()
    conn.close()
    assert scan(leaky, leak_terms())


def test_leakcheck_accepts_one_file(samples):
    from rca.leakcheck import main
    assert main([str(samples["sample_01"])]) == 0
