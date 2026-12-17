"""End-to-end quality gates using built artificial artifacts and targeted corruption."""
import json
import hashlib

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from core.calendar import build_calendar
from core.config import Paths
from core.data.profile import profile_all
from core.data.store import Store, qs
from core.financial.available import build_financial_available
from core.financial.quarters import build_quarterly_and_ttm
from core.market.prices import build_adjusted_price
from core.market.state import build_stock_state
from core.market.trading import build_trade_status
from core.quality.checks import TABLES, Quality, check_data_quality
from core.universe.research import build_research_universe


@pytest.fixture
def quality_store(tmp_path, golden_root):
    with Store(Paths(golden_root, tmp_path / "middle")) as store:
        core = sorted(table for table, spec in store.tables.items() if spec.get("stage1"))
        assert len(core) == 11
        profile_all(store, core)
        build_calendar(store)
        build_adjusted_price(store)
        build_stock_state(store)
        build_trade_status(store)
        build_financial_available(store)
        build_quarterly_and_ttm(store)
        build_research_universe(store)
        yield store


def _failed_report(store, *, verify_files=False):
    with pytest.raises(ValueError):
        check_data_quality(store, l0_scope="core", verify_files=verify_files)
    path = store.paths.output("l2", "data_quality_report", "report.json")
    assert path.is_file()
    assert store.paths.output("l2", "data_quality_report", "REPORT.md").is_file()
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert report["failures"]
    for failure in report["failures"]:
        assert {"table", "check", "fields", "samples"} <= failure.keys()
    return report


def _assert_context(report, table, field, *, code=None, day=None):
    matching = [failure for failure in report["failures"] if failure["table"] == table]
    assert matching, report["failures"]
    serialized = json.dumps(matching, ensure_ascii=False)
    assert field in serialized
    if code:
        assert code in serialized
    if day:
        assert day in serialized


def test_complete_golden_pipeline_passes_supported_scope_and_reports_deferrals(quality_store):
    report = check_data_quality(quality_store, l0_scope="core", verify_files=True)
    assert report["passed"] is True
    assert report["full_phase_passed"] is False
    assert report["failures"] == []
    assert report["capabilities"]["historical_st"]["status"] == "active"
    assert report["capabilities"]["historical_st"]["reason"]
    assert report["capabilities"]["historical_delisting_period"]["status"] == "active"
    for table in ("daily_calendar", "daily_adjusted_price", "daily_stock_state", "daily_trade_status",
                  "financial_available", "quarterly_financial", "ttm_financial", "daily_research_universe",
                  "research_universe_config"):
        profile = report["tables"][table]
        assert {"schema", "rows", "null_counts", "date_ranges", "primary_key", "fingerprint", "sha256"} <= profile.keys()
        assert profile["rows"] > 0
    config = quality_store.output_relation("l2", "research_universe_config")
    assert quality_store.db.execute(f"SELECT count(*) FROM {config} WHERE status='deferred'").fetchone()[0] == 0
    assert quality_store.paths.output("l2", "data_quality_report", "report.json").is_file()
    assert quality_store.paths.output("l2", "data_quality_report", "REPORT.md").is_file()


@pytest.mark.parametrize("identity", ["config_hash", "code_hash"])
def test_existing_artifacts_survive_current_code_and_config_identity_change(quality_store, monkeypatch, identity):
    paths = [quality_store.paths.output(layer, name, "manifest.json")
             for name, (layer, _key, _schema) in TABLES.items()]
    originals = {path: path.read_bytes() for path in paths}
    monkeypatch.setattr(quality_store, identity, "current-working-tree-identity")
    report = check_data_quality(quality_store, l0_scope="core", verify_files=True)
    assert report["passed"] is True and report["failures"] == []
    assert report[identity] == "current-working-tree-identity"
    assert {path: path.read_bytes() for path in paths} == originals


def test_stage1_builders_use_fixed_rules_without_single_value_reads(quality_store, monkeypatch):
    from copy import deepcopy

    store = quality_store
    tables = [("l1", name) for name in (
        "daily_adjusted_price", "daily_stock_state", "daily_trade_status",
        "financial_available", "quarterly_financial", "ttm_financial")]
    tables += [("l2", "research_universe_config"), ("l2", "daily_research_universe")]

    def rows():
        return {(layer, name): store.rows(
            f"SELECT * FROM {store.output_relation(layer, name)} ORDER BY ALL")
            for layer, name in tables}

    expected = rows()
    # Only the in-memory builder inputs lose these metadata keys. The real YAML
    # and its provenance/hash remain untouched; universe payload inputs stay intact.
    rules = deepcopy(store.rules)
    rules.pop("historical_status")
    rules.pop("price_adjustment")
    for key in ("announcement_rule", "version_identity", "invalid_announcement_policy",
                "missing_quarter_policy", "same_effective_date_metric_conflict_policy",
                "update_flag_is_tiebreaker", "report_types"):
        rules["financial"].pop(key)
    for key in ("limit_price_policy", "intraday_suspension_policy"):
        rules["trade_status"].pop(key)
    monkeypatch.setattr(store, "rules", rules)
    build_adjusted_price(store)
    build_stock_state(store)
    build_trade_status(store)
    build_financial_available(store)
    build_quarterly_and_ttm(store)
    build_research_universe(store)
    # Includes the full universe config rows (config_id/config_json) and schemas
    # represented by row fields, not just derived numeric values.
    assert rows() == expected


@pytest.mark.parametrize("delisting_period", [True, None])
def test_universe_quality_matches_delisting_exclusion_and_unknown(quality_store, delisting_period):
    store = quality_store
    source = store.output_relation("l1", "daily_stock_state")
    value = "true" if delisting_period else "NULL::BOOLEAN"
    store.publish("l1", "daily_stock_state", f"""SELECT * REPLACE (
        CASE WHEN ts_code='000001.SZ' THEN true ELSE is_listed END AS is_listed,
        CASE WHEN ts_code='000001.SZ' THEN false ELSE is_delisted END AS is_delisted,
        CASE WHEN ts_code='000001.SZ' THEN true ELSE is_a_share END AS is_a_share,
        CASE WHEN ts_code='000001.SZ' THEN false ELSE is_st END AS is_st,
        CASE WHEN ts_code='000001.SZ' THEN {value} ELSE is_delisting_period END AS is_delisting_period
    ) FROM {source}""", ["trade_date", "ts_code"])
    build_research_universe(store)
    quality = Quality(store, None, None, "core")
    quality.relations = {name: store.output_relation(layer, name) for layer, name in (
        ("l1", "daily_stock_state"), ("l1", "daily_trade_status"),
        ("l2", "research_universe_config"), ("l2", "daily_research_universe"))}
    quality.universe()
    assert quality.report["failures"] == []
    universe = quality.relations["daily_research_universe"]
    config = quality.relations["research_universe_config"]
    rows = store.rows(f"""SELECT u.is_in_universe FROM {universe} u
        JOIN {config} c USING(universe_id) WHERE u.ts_code='000001.SZ' AND c.exclude_st""")
    assert rows
    assert all(row["is_in_universe"] is (False if delisting_period else None) for row in rows)
    store.db.execute(f"""CREATE TEMP TABLE corrupted_universe AS SELECT * REPLACE (
        CASE WHEN ts_code='000001.SZ' THEN true ELSE is_in_universe END AS is_in_universe
    ) FROM {universe}""")
    quality.relations["daily_research_universe"] = "corrupted_universe"
    quality.universe()
    assert any(failure["check"] == "membership_eligibility" for failure in quality.report["failures"])


def test_return_across_a_missing_trading_day_is_reported_with_security_and_date(quality_store):
    source = quality_store.output_relation("l1", "daily_adjusted_price")
    quality_store.publish(
        "l1", "daily_adjusted_price",
        f"SELECT * REPLACE (CASE WHEN ts_code='000001.SZ' AND trade_date=DATE '2019-01-10' "
        f"THEN 0.25 ELSE ret_1d END AS ret_1d) FROM {source}",
        ["trade_date", "ts_code"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "daily_adjusted_price", "ret_1d", code="000001.SZ", day="2019-01-10")


@pytest.mark.parametrize("value", ["NULL", "'nan'::DOUBLE", "'inf'::DOUBLE"])
def test_missing_or_nonfinite_consecutive_day_return_is_rejected(quality_store, value):
    source = quality_store.output_relation("l1", "daily_adjusted_price")
    quality_store.publish(
        "l1", "daily_adjusted_price",
        f"SELECT * REPLACE (CASE WHEN ts_code='000001.SZ' AND trade_date=DATE '2019-01-07' "
        f"THEN {value} ELSE ret_1d END AS ret_1d) FROM {source}",
        ["trade_date", "ts_code"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "daily_adjusted_price", "ret_1d", code="000001.SZ", day="2019-01-07")
    assert any(f["check"] == "return_across_gap" for f in report["failures"])


def test_consistently_changed_raw_and_adjusted_prices_still_must_match_raw_source(quality_store):
    source = quality_store.output_relation("l1", "daily_adjusted_price")
    condition = "ts_code='000001.SZ' AND trade_date=DATE '2019-01-08'"
    replacements = [f"CASE WHEN {condition} THEN 50 ELSE {field} END AS {field}" for field in ("open", "high", "low", "close")]
    replacements += [f"CASE WHEN {condition} THEN 100 ELSE adjusted_{field} END AS adjusted_{field}" for field in ("open", "high", "low", "close")]
    replacements += [f"CASE WHEN {condition} THEN 100.0/99-1 ELSE ret_1d END AS ret_1d"]
    quality_store.publish(
        "l1", "daily_adjusted_price", f"SELECT * REPLACE ({','.join(replacements)}) FROM {source}",
        ["trade_date", "ts_code"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "daily_adjusted_price", "close", code="000001.SZ", day="2019-01-08")


def test_current_upstream_fingerprint_must_match_downstream_provenance(quality_store):
    path = quality_store.paths.output("l1", "daily_calendar", "part-00000.parquet")
    original = pq.ParquetFile(path).read()
    metadata = dict(original.schema.metadata or {})
    metadata[b"quality_test_marker"] = b"new upstream publication"
    pq.write_table(original.replace_schema_metadata(metadata), path)
    manifest_path = quality_store.paths.output("l1", "daily_calendar", "manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    new_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    assert new_hash != manifest["sha256"]
    manifest["sha256"] = new_hash
    quality_store.write_json(("l1", "daily_calendar", "manifest.json"), manifest)
    report = _failed_report(quality_store, verify_files=True)
    _assert_context(report, "daily_adjusted_price", "upstream")
    assert "daily_calendar" in json.dumps(report["failures"])


def test_missing_l0_profile_fails_with_a_saved_report(quality_store):
    quality_store.paths.output("l0", "profiles", "stock_basic.json").unlink()
    report = _failed_report(quality_store)
    assert "stock_basic" in json.dumps(report["failures"], ensure_ascii=False)


def test_duplicate_output_key_reports_its_date_and_security(quality_store):
    path = quality_store.paths.output("l1", "daily_adjusted_price", "part-00000.parquet")
    original = pq.ParquetFile(path).read()
    pq.write_table(pa.concat_tables([original, original.slice(0, 1)]), path)
    report = _failed_report(quality_store)
    _assert_context(report, "daily_adjusted_price", "ts_code", code="000001.SZ", day="2018-12-17")


@pytest.mark.parametrize("corruption,field", [("missing_field", "adjusted_close"), ("wrong_type", "trade_date")])
def test_output_schema_corruption_is_reported_before_query_failure(quality_store, corruption, field):
    path = quality_store.paths.output("l1", "daily_adjusted_price", "part-00000.parquet")
    original = pq.ParquetFile(path).read()
    if corruption == "missing_field":
        changed = original.drop_columns([field])
    else:
        index = original.schema.get_field_index(field)
        changed = original.set_column(index, field, original[field].cast(pa.string()))
    pq.write_table(changed, path)
    report = _failed_report(quality_store)
    _assert_context(report, "daily_adjusted_price", field)


def test_financial_record_cannot_be_visible_on_its_announcement_day(quality_store):
    relation = quality_store.output_relation("l1", "financial_available")
    quality_store.publish(
        "l1", "financial_available",
        f"SELECT * REPLACE (CASE WHEN source_table='income_vip' AND ts_code='000001.SZ' "
        f"AND end_date=DATE '2018-03-31' THEN ann_date ELSE available_date END AS available_date) FROM {relation}",
        ["source_table", "record_id"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "financial_available", "available_date", code="000001.SZ", day="2018-12-20")


def test_consistent_financial_date_mapping_must_still_match_preserved_raw_dates(quality_store):
    relation = quality_store.output_relation("l1", "financial_available")
    condition = "source_table='balancesheet_vip' AND ts_code='000001.SZ' AND end_date=DATE '2018-03-31'"
    replacements = [f"CASE WHEN {condition} THEN DATE '2018-12-19' ELSE {field} END AS {field}"
                    for field in ("ann_date", "f_ann_date", "effective_ann_date")]
    replacements.append(f"CASE WHEN {condition} THEN DATE '2018-12-20' ELSE available_date END AS available_date")
    quality_store.publish(
        "l1", "financial_available", f"SELECT * REPLACE ({','.join(replacements)}) FROM {relation}",
        ["source_table", "record_id"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "financial_available", "ann_date", code="000001.SZ", day="2018-12-19")


def test_valid_ttm_requires_four_actual_quarter_lineage_ids(quality_store):
    relation = quality_store.output_relation("l1", "ttm_financial")
    quality_store.publish(
        "l1", "ttm_financial",
        f"SELECT * REPLACE (CASE WHEN source_table='income_vip' AND ts_code='000001.SZ' "
        f"AND metric='revenue' AND end_date=DATE '2018-12-31' AND available_date=DATE '2019-01-07' "
        f"THEN list_slice(source_quarter_ids,1,3) ELSE source_quarter_ids END AS source_quarter_ids) FROM {relation}",
        ["source_table", "ts_code", "metric", "end_date", "available_date"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "ttm_financial", "source_quarter_ids", code="000001.SZ", day="2018-12-31")


def test_ttm_cannot_reference_a_future_quarter_revision(quality_store):
    quarters = quality_store.output_relation("l1", "quarterly_financial")
    future_id = quality_store.db.execute(
        f"SELECT version_id FROM {quarters} WHERE source_table='income_vip' AND ts_code='000001.SZ' "
        "AND metric='revenue' AND end_date=DATE '2018-06-30' AND available_date=DATE '2019-01-14'"
    ).fetchone()[0]
    relation = quality_store.output_relation("l1", "ttm_financial")
    quality_store.publish(
        "l1", "ttm_financial",
        f"SELECT * REPLACE (CASE WHEN source_table='income_vip' AND ts_code='000001.SZ' "
        f"AND metric='revenue' AND end_date=DATE '2018-12-31' AND available_date=DATE '2019-01-07' "
        f"THEN [source_quarter_ids[1],{qs(future_id)},source_quarter_ids[3],source_quarter_ids[4]] "
        f"ELSE source_quarter_ids END AS source_quarter_ids) FROM {relation}",
        ["source_table", "ts_code", "metric", "end_date", "available_date"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "ttm_financial", "source_quarter_ids", code="000001.SZ", day="2019-01-07")


@pytest.mark.parametrize("corruption", ["wrong_metric", "unavailable_source"])
def test_ttm_quarter_lineage_rejects_wrong_metric_or_unavailable_source(quality_store, corruption):
    quality = Quality(quality_store, None, None, "core")
    quality.relations = {name: quality_store.output_relation("l1", name) for name in (
        "daily_calendar", "financial_available", "quarterly_financial", "ttm_financial")}
    quarters, ttm = quality.relations["quarterly_financial"], quality.relations["ttm_financial"]
    if corruption == "wrong_metric":
        other_id = quality_store.db.execute(f"SELECT version_id FROM {quarters} WHERE source_table='income_vip' "
            "AND ts_code='000001.SZ' AND metric='n_income_attr_p' AND end_date=DATE '2018-03-31'").fetchone()[0]
        quality_store.db.execute(f"""CREATE TEMP TABLE changed_ttm AS SELECT * REPLACE (
            CASE WHEN source_table='income_vip' AND ts_code='000001.SZ' AND metric='revenue'
                AND status='available' THEN [{qs(other_id)},source_quarter_ids[2],source_quarter_ids[3],source_quarter_ids[4]]
            ELSE source_quarter_ids END AS source_quarter_ids) FROM {ttm}""")
        quality.relations["ttm_financial"] = "changed_ttm"
    else:
        quality_store.db.execute(f"""CREATE TEMP TABLE changed_quarters AS SELECT * REPLACE (
            CASE WHEN ts_code='000001.SZ' AND metric='revenue' AND end_date=DATE '2018-03-31'
            THEN 'missing_quarter' ELSE status END AS status) FROM {quarters}""")
        quality.relations["quarterly_financial"] = "changed_quarters"
    quality.financial()
    assert any(f["check"] == "quarter_lineage" for f in quality.report["failures"])


def test_ttm_cannot_reuse_an_obsolete_quarter_when_a_newer_revision_is_visible(quality_store):
    quarters = quality_store.output_relation("l1", "quarterly_financial")
    old_id = quality_store.db.execute(
        f"SELECT version_id FROM {quarters} WHERE source_table='income_vip' AND ts_code='000001.SZ' "
        "AND metric='revenue' AND end_date=DATE '2018-06-30' AND available_date=DATE '2018-12-24'"
    ).fetchone()[0]
    relation = quality_store.output_relation("l1", "ttm_financial")
    condition = ("source_table='income_vip' AND ts_code='000001.SZ' AND metric='revenue' "
                 "AND end_date=DATE '2018-12-31' AND available_date=DATE '2019-01-14'")
    changed_quarters = quality_store.db.execute(
        f"SELECT source_quarter_ids FROM {relation} WHERE {condition}"
    ).fetchone()[0]
    changed_quarters[1] = old_id
    changed_records = [row[0] for row in quality_store.db.execute(
        f"SELECT DISTINCT unnest(source_record_ids) AS record_id FROM {quarters} "
        f"WHERE version_id IN ({','.join(qs(i) for i in changed_quarters)}) ORDER BY record_id"
    ).fetchall()]
    quality_store.publish(
        "l1", "ttm_financial",
        f"SELECT * REPLACE (CASE WHEN {condition} "
        f"THEN [{','.join(qs(i) for i in changed_quarters)}] "
        f"ELSE source_quarter_ids END AS source_quarter_ids, "
        f"CASE WHEN {condition} THEN [{','.join(qs(i) for i in changed_records)}] "
        f"ELSE source_record_ids END AS source_record_ids, "
        f"CASE WHEN {condition} THEN value-2 ELSE value END AS value) FROM {relation}",
        ["source_table", "ts_code", "metric", "end_date", "available_date"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "ttm_financial", "source_quarter_ids", code="000001.SZ", day="2019-01-14")


@pytest.mark.parametrize("periods", [
    "[]::DATE[]", "NULL::DATE[]", "[NULL::DATE,DATE '2018-06-30']",
    "[DATE '2017-12-31',DATE '2018-06-30']",
    "[DATE '2018-01-31',DATE '2018-06-30']",
    "[DATE '2018-03-31',DATE '2018-09-30']",
])
def test_available_quarter_period_properties_reject_invalid_source_periods(quality_store, periods):
    quality = Quality(quality_store, None, None, "core")
    quality.relations = {name: quality_store.output_relation("l1", name) for name in (
        "daily_calendar", "financial_available", "quarterly_financial", "ttm_financial")}
    source = quality.relations["quarterly_financial"]
    quality_store.db.execute(f"""CREATE TEMP TABLE changed_quarters AS SELECT * REPLACE (
        CASE WHEN ts_code='000001.SZ' AND end_date=DATE '2018-06-30' THEN {periods}
        ELSE source_end_dates END AS source_end_dates) FROM {source}""")
    quality.relations["quarterly_financial"] = "changed_quarters"
    quality.financial()
    assert any(f["check"] == "quarter_period_properties" for f in quality.report["failures"])


def test_quarter_lineage_must_reference_the_correct_report_period_even_on_same_visible_day(quality_store):
    financial = quality_store.output_relation("l1", "financial_available")
    wrong_ids = [row[0] for row in quality_store.db.execute(
        f"SELECT record_id FROM {financial} WHERE source_table='income_vip' AND ts_code='000001.SZ' "
        "AND end_date IN (DATE '2018-03-31',DATE '2018-09-30') ORDER BY record_id"
    ).fetchall()]
    assert len(wrong_ids) == 2
    relation = quality_store.output_relation("l1", "quarterly_financial")
    condition = ("source_table='income_vip' AND ts_code='000001.SZ' AND metric='revenue' "
                 "AND end_date=DATE '2018-06-30' AND available_date=DATE '2018-12-24'")
    assert quality_store.db.execute(f"SELECT count(*) FROM {relation} WHERE {condition}").fetchone()[0] == 1
    quality_store.publish(
        "l1", "quarterly_financial",
        f"SELECT * REPLACE (CASE WHEN {condition} THEN [{','.join(qs(i) for i in wrong_ids)}] "
        f"ELSE source_record_ids END AS source_record_ids) FROM {relation}",
        ["source_table", "ts_code", "metric", "end_date", "available_date"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "quarterly_financial", "source_record_ids", code="000001.SZ", day="2018-06-30")
    assert any(f["table"] == "quarterly_financial" and f["check"] == "source_record_lineage"
               for f in report["failures"])


@pytest.mark.parametrize("other_announcement", ["2018-12-20", "2018-12-21"])
def test_visible_source_watermark_rejects_omitted_ties_and_obsolete_sources(quality_store, other_announcement):
    quality = Quality(quality_store, None, None, "core")
    quality.relations = {name: quality_store.output_relation("l1", name) for name in (
        "daily_calendar", "financial_available", "quarterly_financial", "ttm_financial")}
    source = quality.relations["financial_available"]
    # A newly visible source record is either tied with or later than the used
    # Q1 record. Neither can be ignored merely because the quarterly amount fits.
    quality_store.db.execute(f"""CREATE TEMP TABLE changed_financial AS SELECT * FROM {source}
        UNION ALL BY NAME SELECT * REPLACE (record_id || '_other' AS record_id,
            DATE '{other_announcement}' AS effective_ann_date) FROM {source}
        WHERE source_table='income_vip' AND ts_code='000001.SZ' AND end_date=DATE '2018-03-31'""")
    quality.relations["financial_available"] = "changed_financial"
    quality.financial()
    assert any(f["check"] == "visible_source_watermark" for f in quality.report["failures"])


def test_coherent_amount_corruption_is_detected_by_manual_oracles_not_recalculation(quality_store):
    relation = quality_store.output_relation("l1", "quarterly_financial")
    condition = ("source_table='income_vip' AND ts_code='000001.SZ' AND metric='revenue' "
                 "AND end_date=DATE '2018-03-31' AND available_date=DATE '2018-12-21'")
    changed_id, old_value = quality_store.db.execute(
        f"SELECT version_id,value FROM {relation} WHERE {condition}"
    ).fetchone()
    assert old_value == 10
    quality_store.publish(
        "l1", "quarterly_financial",
        f"SELECT * REPLACE (CASE WHEN {condition} THEN value+1 ELSE value END AS value) FROM {relation}",
        ["source_table", "ts_code", "metric", "end_date", "available_date"],
    )
    quality_store.output_relation("l1", "quarterly_financial")
    ttm = quality_store.output_relation("l1", "ttm_financial")
    ttm_condition = f"status='available' AND list_contains(source_quarter_ids,{qs(changed_id)})"
    assert quality_store.db.execute(f"SELECT count(*) FROM {ttm} WHERE {ttm_condition}").fetchone()[0] == 2
    assert [r["value"] for r in quality_store.rows(f"SELECT value FROM {ttm} WHERE {ttm_condition}")] == [100, 100]
    quality_store.publish(
        "l1", "ttm_financial",
        f"SELECT * REPLACE (CASE WHEN {ttm_condition} THEN value+1 ELSE value END AS value) FROM {ttm}",
        ["source_table", "ts_code", "metric", "end_date", "available_date"],
    )
    quarters = quality_store.output_relation("l1", "quarterly_financial")
    ttm = quality_store.output_relation("l1", "ttm_financial")
    # The independent hand oracle still detects a coordinated +1 mutation,
    # even though all lineage and status properties remain consistent.
    with pytest.raises(AssertionError):
        assert quality_store.db.execute(f"SELECT value FROM {quarters} WHERE {condition}").fetchone()[0] == 10
    with pytest.raises(AssertionError):
        assert [r["value"] for r in quality_store.rows(f"SELECT value FROM {ttm} WHERE {ttm_condition}")] == [100, 100]
    quality = Quality(quality_store, None, None, "core")
    quality.relations = {name: quality_store.output_relation("l1", name) for name in (
        "daily_calendar", "financial_available", "quarterly_financial", "ttm_financial")}
    quality.financial()
    assert quality.report["failures"] == []


def test_delisted_security_cannot_enter_universe_but_earlier_sample_is_preserved(quality_store):
    relation = quality_store.output_relation("l2", "daily_research_universe")
    earlier = "universe_id='all_a' AND ts_code='600001.SH' AND trade_date=DATE '2019-01-22'"
    assert quality_store.db.execute(f"SELECT is_in_universe FROM {relation} WHERE {earlier}").fetchone()[0] is True
    condition = "universe_id='all_a' AND ts_code='600001.SH' AND trade_date=DATE '2019-01-23'"
    quality_store.publish(
        "l2", "daily_research_universe",
        f"SELECT * REPLACE (CASE WHEN {condition} THEN true ELSE is_in_universe END AS is_in_universe, "
        f"CASE WHEN {condition} THEN NULL ELSE exclusion_reason END AS exclusion_reason) FROM {relation}",
        ["trade_date", "ts_code", "universe_id"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "daily_research_universe", "is_in_universe", code="600001.SH", day="2019-01-23")
    assert any(f["check"] == "membership_eligibility" for f in report["failures"])


@pytest.mark.parametrize("membership,reason", [
    ("true", "'EXCLUDED_ST'"), ("NULL::BOOLEAN", "NULL::VARCHAR"), ("false", "NULL::VARCHAR"),
])
def test_universe_membership_and_reason_properties_are_preserved(quality_store, membership, reason):
    quality = Quality(quality_store, None, None, "core")
    quality.relations = {name: quality_store.output_relation(layer, name) for layer, name in (
        ("l1", "daily_stock_state"), ("l1", "daily_trade_status"),
        ("l2", "research_universe_config"), ("l2", "daily_research_universe"))}
    source = quality.relations["daily_research_universe"]
    quality_store.db.execute(f"""CREATE TEMP TABLE changed_universe AS SELECT * REPLACE (
        {membership} AS is_in_universe,{reason} AS exclusion_reason) FROM {source}""")
    quality.relations["daily_research_universe"] = "changed_universe"
    quality.universe()
    assert any(f["check"] == "membership_reasons" for f in quality.report["failures"])


def test_unknown_historical_state_cannot_carry_a_known_st_flag(quality_store):
    relation = quality_store.output_relation("l1", "daily_stock_state")
    condition = "ts_code='000001.SZ' AND trade_date=DATE '2019-01-10'"
    quality_store.publish(
        "l1", "daily_stock_state",
        f"SELECT * REPLACE (CASE WHEN {condition} THEN true ELSE is_st END AS is_st, "
        f"CASE WHEN {condition} THEN 'namechange_uncovered' ELSE historical_state_status END AS historical_state_status) FROM {relation}",
        ["trade_date", "ts_code"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "daily_stock_state", "is_st", code="000001.SZ", day="2019-01-10")


def test_partially_known_ambiguous_history_is_not_guessed_or_rejected(quality_store):
    quality = Quality(quality_store, None, None, "core")
    quality.relations = {name: quality_store.output_relation("l1", name)
                         for name in ("daily_calendar", "daily_stock_state")}
    source = quality.relations["daily_stock_state"]
    condition = "ts_code='000002.SZ' AND trade_date=DATE '2019-01-08'"
    quality_store.db.execute(f"""CREATE TEMP TABLE ambiguous_state AS SELECT * REPLACE (
        CASE WHEN {condition} THEN NULL ELSE is_star_st END AS is_star_st,
        CASE WHEN {condition} THEN 'namechange_ambiguous' ELSE historical_state_status END AS historical_state_status
        ) FROM {source}""")
    quality.relations["daily_stock_state"] = "ambiguous_state"
    quality.market()
    assert quality.report["failures"] == []
    row = quality_store.rows(f"SELECT is_st,is_star_st FROM ambiguous_state WHERE {condition}")[0]
    assert row == {"is_st": True, "is_star_st": None}


@pytest.mark.parametrize("replacement", [
    "'known-board'::VARCHAR AS board",
    "NULL::VARCHAR AS name_source_file",
    "NULL::BIGINT AS name_source_row",
])
def test_historical_properties_and_real_name_lineage_are_preserved(quality_store, replacement):
    quality = Quality(quality_store, None, None, "core")
    quality.relations = {name: quality_store.output_relation("l1", name)
                         for name in ("daily_calendar", "daily_stock_state")}
    source = quality.relations["daily_stock_state"]
    quality_store.db.execute(f"CREATE TEMP TABLE changed_state AS SELECT * REPLACE ({replacement}) FROM {source}")
    quality.relations["daily_stock_state"] = "changed_state"
    quality.market()
    expected = "historical_state_properties" if "AS board" in replacement else "historical_name_lineage"
    assert any(f["check"] == expected for f in quality.report["failures"])


def test_limit_direction_cannot_allow_buying_even_with_a_reason(quality_store):
    relation = quality_store.output_relation("l1", "daily_trade_status")
    condition = "ts_code='000001.SZ' AND trade_date=DATE '2019-01-08'"
    quality_store.publish(
        "l1", "daily_trade_status",
        f"SELECT * REPLACE (CASE WHEN {condition} THEN true ELSE is_limit_up END AS is_limit_up, "
        f"CASE WHEN {condition} THEN 'LIMIT_UP' ELSE cannot_buy_reason END AS cannot_buy_reason, "
        f"CASE WHEN {condition} THEN true ELSE can_buy END AS can_buy) FROM {relation}",
        ["trade_date", "ts_code"],
    )
    report = _failed_report(quality_store)
    _assert_context(report, "daily_trade_status", "is_limit_up", code="000001.SZ", day="2019-01-08")
    assert any(f["check"] == "directional_constraints" for f in report["failures"])


def test_output_file_fingerprint_detects_valid_parquet_metadata_tampering(quality_store):
    path = quality_store.paths.output("l1", "daily_adjusted_price", "part-00000.parquet")
    original = pq.ParquetFile(path).read()
    metadata = dict(original.schema.metadata or {})
    metadata[b"quality_test_marker"] = b"tampered without changing logical rows"
    pq.write_table(original.replace_schema_metadata(metadata), path)
    report = _failed_report(quality_store, verify_files=True)
    failures = [failure for failure in report["failures"] if failure["table"] == "daily_adjusted_price"]
    assert failures
    text = json.dumps(failures).lower()
    assert "sha256" in text or "fingerprint" in text or "hash" in text
