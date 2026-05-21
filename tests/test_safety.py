from validator.safety import safety_check


def test_select_is_safe():
    r = safety_check("select * from {{ ref('foo') }} where 1=1")
    assert r["safe"] is True
    assert r["issues"] == []


def test_drop_table_is_unsafe():
    r = safety_check("drop table customers;")
    assert r["safe"] is False
    assert any("dangerous_statement" in i for i in r["issues"])


def test_naked_delete_is_unsafe():
    r = safety_check("delete from customers;")
    assert r["safe"] is False
    assert any("naked_dml" in i for i in r["issues"])


def test_update_with_where_is_safer():
    r = safety_check("update customers set active = false where id = 1")
    # Still a DML — we just don't tag it as naked_dml. We don't claim it's safe
    # to *apply* automatically, but it shouldn't fail the naked_dml check.
    assert not any("naked_dml" in i for i in r["issues"])


def test_xp_cmdshell_is_unsafe():
    r = safety_check("select 1; exec xp_cmdshell('rm -rf /');")
    assert r["safe"] is False
    assert any("xp_cmdshell" in i for i in r["issues"])
