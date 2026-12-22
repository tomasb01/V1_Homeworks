"""The chef's web page, used like a browser would: GET the page, POST the form, read what comes back.

The page holds no rules of its own, so these tests check two things: that the chef sees what he must see,
and that the page cannot be used to get around the rules (approve twice, change a stale draft, forge a request)."""

from contextlib import closing
from datetime import date

import pytest
from helpers import ScriptedModels, checkpoint_location, new_location
from starlette.testclient import TestClient

from restaurant.cli import main
from restaurant.db import connect
from restaurant.seed import seed
from restaurant.web import create_app, render_estimates

WEEK = "2026-12-28"
ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = new_location(tmp_path)
    with closing(connect(db)) as c:
        seed(c, today=date(2026, 12, 21))
    monkeypatch.setenv("RESTAURANT_DB", str(db))
    monkeypatch.setenv("CHECKPOINT_URL", checkpoint_location(tmp_path, db))
    monkeypatch.delenv("CHEF_PASSWORD", raising=False)
    monkeypatch.delenv("MCP_URL", raising=False)
    return db


@pytest.fixture
def client(env):
    with TestClient(create_app(), follow_redirects=False) as c:
        yield c


def plan(env, capfd):
    assert main(["plan", "--week", WEEK], models=ScriptedModels()) == 0
    capfd.readouterr()


def orders(env):
    with closing(connect(env)) as c:
        return [dict(r) for r in c.execute("SELECT id, status FROM order_batches")]


def line(env, ingredient):
    with closing(connect(env)) as c:
        return dict(c.execute("SELECT l.id, l.qty FROM order_lines l JOIN ingredients i ON i.id = l.ingredient_id "
                              "WHERE i.name = ?", (ingredient,)).fetchone())


def open_page(client, week=WEEK):
    """The page as the chef sees it: without the <script> text (which holds the same words as the page)."""
    import re
    r = client.get(f"/?week={week}")
    assert r.status_code == 200
    return re.sub(r"<script.*?</script>", "", r.text, flags=re.S)


def form(client, week=WEEK, action="approve", batch_id=1, **qty):
    data = {"csrf": client.cookies["csrf"], "week": week, "action": action, "batch_id": str(batch_id)}
    data.update({f"qty_{k}": str(v) for k, v in qty.items()})
    return client.post("/decide", data=data, headers=ORIGIN)


def result_of(response):
    assert response.status_code == 303, response.text
    return response.headers["location"].split("result=")[1]


# ------------------------------------------------------------ what the chef sees

def test_a_week_that_is_not_planned_says_so(client):
    assert "zatím není naplánovaný" in open_page(client)


def test_the_draft_shows_what_the_chef_must_decide(env, client, capfd):
    plan(env, capfd)
    text = open_page(client)
    assert "Souhrn objednávky č. 1" in text and "Řeznictví Dvořák" in text and "kachní stehno" in text
    assert "Domácí koláč z pohanky: 40 porcí" in text and "záloha" not in text     # the estimate is flagged for checking
    assert "bageta: potřeba 20,4 ks" in text                                       # the pack rounding the chef may undo
    assert "Schválit a odeslat" in text and "Zamítnout" in text
    assert f"name='qty_{line(env, 'bageta')['id']}'" in text                       # every line has a quantity field


def cards(text):
    """{dish: {ingredient: (order column, supplier column)}} read from the page."""
    import html as h
    import re
    out = {}
    for card in text.split("<div class='box dish'>")[1:]:
        dish = h.unescape(re.search(r"<h3>(.*?) <span", card).group(1))
        rows = {}
        for row in re.findall(r"<tr><td>(.*?)</tr>", card.split("</table>")[0], re.S):
            row = re.sub(r"<input[^>]*value='([^']*)'[^>]*>", r"\1", row)          # a quantity field counts as its value
            cells = [h.unescape(" ".join(re.sub(r"<[^>]+>", " ", c).split())) for c in re.findall(r"(?:^|<td[^>]*>)(.*?)</td>", "<td>" + row, re.S)]
            rows[cells[0]] = (cells[3], cells[4])
        out[dish] = rows
    return out


def test_every_dish_shows_its_whole_recipe_with_the_order_and_the_supplier(env, client, capfd):
    plan(env, capfd)
    shown = cards(open_page(client))
    with closing(connect(env)) as c:
        menu = {}
        for r in c.execute("SELECT d.name AS dish, i.name AS ingredient FROM menu m JOIN dishes d ON d.id = m.dish_id "
                           "JOIN recipe_lines r ON r.dish_id = d.id JOIN ingredients i ON i.id = r.ingredient_id "
                           "WHERE m.week_start = ?", (WEEK,)):
            menu.setdefault(r["dish"], set()).add(r["ingredient"])
    assert set(shown) == set(menu) and len(menu) == 5
    for dish, ingredients in menu.items():
        assert set(shown[dish]) == ingredients, dish                     # not one ingredient of the recipe is missing


def test_an_ingredient_shows_how_much_is_ordered_and_from_whom(env, client, capfd):
    plan(env, capfd)
    potato = cards(open_page(client))["Domácí bramborák s tapiokovou moukou"]
    assert potato["tapiokový škrob"][0].startswith("5 kg") and potato["tapiokový škrob"][1] == "Velkoobchod Mléko & Sucho"
    assert potato["česnek"][1] == "Zelenina Novák"
    assert potato["vejce"][0].startswith("180 ks") and "3 jídla" in potato["vejce"][0]     # shared by 3 dishes: total
    assert "ze skladu" in potato["majoránka sušená"][0] and potato["majoránka sušená"][1] == "–"   # covered by stock


def test_each_supplier_shows_its_total_and_whether_the_minimum_is_met(env, client, capfd):
    plan(env, capfd)
    text = open_page(client)
    assert text.count("mincard good mc") == 3 and "POD MINIMEM" not in text
    assert "Celkem za celou objednávku" in text and "<span id=grand>12450</span> Kč" in text
    form(client, **{str(line(env, "hovězí kližka")["id"]): 0})
    text = open_page(client)
    assert "POD MINIMEM 3000 Kč, chybí 30 Kč" in text and "nelze schválit" in text
    assert "odstraněno z objednávky" in text                                # the recipe card says it too


def test_the_quantity_is_changed_in_the_dish_card_and_the_summary_only_follows(env, client, capfd):
    import re
    plan(env, capfd)
    text = open_page(client)
    cards_part, summary_part = text.split("Souhrn objednávky č. 1")
    bageta = line(env, "bageta")["id"]
    assert cards_part.count(f"name='qty_{bageta}'") == 1                   # the field is in the card of the dish ...
    assert f"name='qty_{bageta}'" not in summary_part                      # ... and NOT in the summary
    assert not re.findall(r"<input[^>]*class=q", summary_part)             # the summary has no field at all here


def test_an_ingredient_in_several_dishes_has_a_field_in_each_card_and_they_agree(env, client, capfd):
    plan(env, capfd)
    text = open_page(client)
    eggs = line(env, "vejce")["id"]
    assert text.count(f"name='qty_{eggs}'") == 3                            # eggs are in 3 dishes
    # the chef changes it in one card; the browser sends the field three times, twice unchanged
    data = {"csrf": client.cookies["csrf"], "week": WEEK, "action": "approve", "batch_id": "1"}
    body = "&".join(f"{k}={v}" for k, v in data.items()) + f"&qty_{eggs}=180&qty_{eggs}=120&qty_{eggs}=180"
    r = client.post("/decide", content=body, headers={**ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})
    assert result_of(r) == "sent" and line(env, "vejce")["qty"] == 120      # 2 packs of 60; the unchanged cards did not undo it


def test_two_cards_that_disagree_are_not_guessed(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    eggs = line(env, "vejce")["id"]
    data = {"csrf": client.cookies["csrf"], "week": WEEK, "action": "approve", "batch_id": "1"}
    body = "&".join(f"{k}={v}" for k, v in data.items()) + f"&qty_{eggs}=120&qty_{eggs}=240"
    r = client.post("/decide", content=body, headers={**ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})
    assert result_of(r) == "invalid" and orders(env) == [{"id": 1, "status": "draft"}] and line(env, "vejce")["qty"] == 180


def test_the_preview_script_knows_the_price_of_every_line(env, client, capfd):
    import json
    import re
    plan(env, capfd)
    open_page(client)
    raw = client.get(f"/?week={WEEK}").text
    prices = json.loads(re.search(r"id=prices>(.*?)</script>", raw, re.S).group(1))
    with closing(connect(env)) as c:
        expected = {str(r["id"]): r["unit_price_czk"] for r in c.execute("SELECT id, unit_price_czk FROM order_lines")}
    assert prices == expected and len(prices) == 21


def test_a_supplier_below_the_minimum_is_marked(env, client, capfd):
    plan(env, capfd)
    assert "POD MINIMEM" not in open_page(client)
    form(client, **{str(line(env, "hovězí kližka")["id"]): 0})
    assert "POD MINIMEM 3000 Kč" in open_page(client)


def test_text_from_the_model_cannot_inject_html():
    html_text = render_estimates([{"dish": "<script>alert(1)</script>", "basis": "estimate", "analog": "<b>x</b>",
                                   "portions": 5, "reason": "<img src=x onerror=alert(1)>"}])
    assert "<script>" not in html_text and "<img" not in html_text and "&lt;script&gt;" in html_text


def test_a_bad_week_is_refused(client):
    assert client.get("/?week=nesmysl").status_code == 400
    assert client.get("/?week=2026-12-29").status_code == 400          # not a Monday


def browser_form(client, text, action="approve", batch_id=1, **changes):
    """What a browser really sends: EVERY field of the page with the value it shows, plus the chef's changes."""
    import re
    fields = dict(re.findall(r"name='qty_(\d+)' value='([^']*)'", text))
    fields.update({str(k): str(v) for k, v in changes.items()})
    data = {"csrf": client.cookies["csrf"], "week": WEEK, "action": action, "batch_id": str(batch_id),
            **{f"qty_{k}": v for k, v in fields.items()}}
    return client.post("/decide", data=data, headers=ORIGIN), fields


def test_fractional_quantities_are_shown_the_way_a_number_field_accepts(env, client, capfd):
    plan(env, capfd)
    text = open_page(client)
    import re
    values = re.findall(r"name='qty_\d+' value='([^']*)'", text) + re.findall(r"step='([^']*)'", text)
    assert values and all(re.fullmatch(r"\d+(\.\d+)?", v) for v in values), values      # no comma, no empty field
    assert any("." in v for v in values)                                                  # there really are fractions (0.5 kg thyme)


def test_approving_without_touching_anything_works_like_in_a_browser(env, client, capfd):
    plan(env, capfd)
    response, fields = browser_form(client, open_page(client))
    assert len(fields) > 15 and result_of(response) == "sent"
    assert orders(env) == [{"id": 1, "status": "sent"}]


def test_one_change_among_all_the_fields_changes_only_that_line(env, client, capfd):
    plan(env, capfd)
    tymian = line(env, "tymián čerstvý")
    response, _ = browser_form(client, open_page(client), **{str(line(env, "bageta")["id"]): 20})
    assert result_of(response) == "sent"
    assert line(env, "bageta")["qty"] == 20 and line(env, "tymián čerstvý")["qty"] == tymian["qty"]


# ------------------------------------------------------------ the chef decides

def test_approving_sends_the_order_once(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    assert result_of(form(client)) == "sent"
    assert orders(env) == [{"id": 1, "status": "sent"}]
    assert "Týden je uzavřený" in open_page(client)


def test_a_changed_quantity_is_saved_before_the_order_is_sent(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    bageta = line(env, "bageta")
    assert bageta["qty"] == 40
    assert result_of(form(client, **{str(bageta["id"]): 20})) == "sent"
    assert line(env, "bageta")["qty"] == 20


def test_only_lines_the_chef_really_changed_are_sent_on(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    before = line(env, "kachní stehno")["qty"]
    form(client, **{str(line(env, "kachní stehno")["id"]): before, str(line(env, "bageta")["id"]): 20})
    assert line(env, "kachní stehno")["qty"] == before


def test_the_rule_stops_the_chef_and_the_draft_stays_a_draft(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    assert result_of(form(client, **{str(line(env, "hovězí kližka")["id"]): 0})) == "refused"
    assert orders(env) == [{"id": 1, "status": "draft"}]               # nothing was sent
    text = open_page(client)
    assert "Schválení nebylo možné" in text and "minimum order not reached" in text and "Schválit a odeslat" in text


def test_a_quantity_that_is_not_whole_packs_is_refused(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    assert result_of(form(client, **{str(line(env, "bageta")["id"]): 7})) == "refused"
    assert orders(env) == [{"id": 1, "status": "draft"}]
    assert "not a whole number of packs" in open_page(client)


def test_after_a_refusal_the_chef_can_correct_it_and_approve(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    form(client, **{str(line(env, "bageta")["id"]): 7})
    assert result_of(form(client, **{str(line(env, "bageta")["id"]): 20})) == "sent"
    assert orders(env) == [{"id": 1, "status": "sent"}]


def test_rejecting_closes_the_draft(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    assert result_of(form(client, action="reject")) == "rejected"
    assert orders(env) == [{"id": 1, "status": "rejected"}]


def test_a_double_click_cannot_send_twice(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    assert result_of(form(client)) == "sent"
    assert result_of(form(client)) == "notwaiting"
    assert orders(env) == [{"id": 1, "status": "sent"}]


def test_a_form_for_another_draft_is_not_applied(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    assert result_of(form(client, batch_id=99)) == "stale"
    assert orders(env) == [{"id": 1, "status": "draft"}]


def test_a_nonsense_quantity_is_refused_before_anything_changes(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    bageta = str(line(env, "bageta")["id"])
    for bad in ("abc", "-5"):
        assert result_of(form(client, **{bageta: bad})) == "invalid"
    assert orders(env) == [{"id": 1, "status": "draft"}] and line(env, "bageta")["qty"] == 40


# ------------------------------------------------------------ the page cannot be used for tricks

def test_a_post_without_the_token_is_refused(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    r = client.post("/decide", data={"week": WEEK, "action": "approve", "batch_id": "1"}, headers=ORIGIN)
    assert r.status_code == 403 and orders(env) == [{"id": 1, "status": "draft"}]


def test_a_post_from_another_site_is_refused(env, client, capfd):
    plan(env, capfd)
    open_page(client)
    r = client.post("/decide", data={"csrf": client.cookies["csrf"], "week": WEEK, "action": "approve", "batch_id": "1"},
                    headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and orders(env) == [{"id": 1, "status": "draft"}]


def test_with_a_password_nothing_works_without_login(env, capfd, monkeypatch):
    plan(env, capfd)
    monkeypatch.setenv("CHEF_PASSWORD", "tajne-heslo")
    with TestClient(create_app(), follow_redirects=False) as c:
        assert c.get(f"/?week={WEEK}").status_code == 401
        assert c.post("/decide", data={"week": WEEK}, headers=ORIGIN).status_code == 401
        assert c.get(f"/?week={WEEK}", auth=("kuchar", "spatne")).status_code == 401
        assert c.get(f"/?week={WEEK}", auth=("kuchar", "tajne-heslo")).status_code == 200
        assert c.get("/healthz").text == "ok"                              # the probe must work without a password


# ------------------------------------------------------------ a service is down

def test_when_the_mcp_server_is_down_nothing_is_sent_and_the_chef_is_told(env, client, capfd, monkeypatch):
    plan(env, capfd)
    open_page(client)
    monkeypatch.setenv("MCP_URL", "http://127.0.0.1:1/mcp")
    r = form(client)
    assert r.status_code == 503 and "nic se neodeslalo" in r.text
    assert orders(env) == [{"id": 1, "status": "draft"}]
