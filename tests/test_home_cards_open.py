"""Home order cards open the order; Dashboard and Command are off the bar (3 Dec 2026)."""
import re
import unittest

import generate
import hub_shell
import order_form
import tools


class HomeCardsOpenTheOrder(unittest.TestCase):
    def test_a_logged_order_links_to_its_card(self):
        o = {"id": 219}
        self.assertEqual(generate.order_href(o), "/ops/order-form.html#order-219")
        self.assertEqual(generate.order_attr(o), ' data-href="/ops/order-form.html#order-219"')
        self.assertEqual(generate.order_open(o, "A &amp; B"),
                         '<a class="o-open" href="/ops/order-form.html#order-219">A &amp; B</a>')

    def test_an_order_with_no_id_stays_plain(self):
        # A Shopify order not yet in our own log has no card to open.
        for o in ({}, {"id": None}, {"id": 0}):
            self.assertEqual(generate.order_href(o), "")
            self.assertEqual(generate.order_attr(o), "")
            self.assertEqual(generate.order_open(o, "Name"), "Name")

    def test_orders_page_answers_the_link(self):
        js = order_form.OF_JS
        self.assertIn("function focusOrder(id)", js)
        self.assertIn("/^order-([0-9]+)$/.exec(h)", js)
        self.assertIn("'<tr data-oid=\"'+o.id+'\"'", js)
        # Only where the Orders tab exists, so the intake form never loads the list.
        start = js.rindex("var h=(location.hash||'').toLowerCase().slice(1);")
        self.assertLess(js.index("""'.tab.on[data-p="orders"]'""", start), js.index("focusOrder(+m[1])", start))

    def test_the_stretched_link_is_kept_off_the_desktop_table(self):
        # A table row cannot hold an absolutely placed link in every browser;
        # outside a media query it could cover the whole page.
        css = hub_shell.ORDERS_CSS
        rule = ".otable tr[data-href] a.o-open::after"
        self.assertEqual(css.count(rule), 1)
        self.assertIn("@media(max-width:1023px){\n  " + rule, css)


class BarWithoutDashboardAndCommand(unittest.TestCase):
    def test_dashboard_is_not_in_the_bar(self):
        nav = hub_shell._appnav("face", True)
        self.assertNotIn('data-tool="dashboard"', nav)
        self.assertEqual(re.findall(r"<span>([A-Za-z]+)</span></a>", nav),
                         ["Home", "Drop", "Orders", "Builds", "Command", "Colourways", "Tools"])

    def test_command_starts_hidden_and_shows_only_as_a_home_page(self):
        nav = hub_shell._appnav("face", True)
        chat = re.search(r'<a class="appitem[^"]*" data-tool="chat"[^>]*>', nav).group(0)
        for bit in ("data-home-only", " hidden", 'aria-hidden="true"', 'tabindex="-1"'):
            self.assertIn(bit, chat)
        self.assertEqual(len(re.findall(r"<a [^>]*\bhidden\b", nav)), 1)
        self.assertIn("a.hasAttribute('data-home-only')", hub_shell.WHOAMI_JS)
        self.assertIn("i.home===(a.getAttribute('href')||'').split('?')[0]", hub_shell.WHOAMI_JS)

    def test_drop_page_applies_the_same_rule(self):
        with open("/root/ops-dashboard/www/drop-index.html", encoding="utf-8") as f:
            drop = f.read()
        self.assertIn("item.hasAttribute('data-home-only')", drop)

    def test_both_keep_a_tile_in_tools(self):
        daily = dict(tools.TOOLS)["Daily"]
        hrefs = {t[3]: t[0] for t in daily}
        self.assertEqual(hrefs.get("/ops/command.html"), "chat")
        self.assertEqual(hrefs.get("/ops/dashboard/"), "dashboard")
        self.assertIn("dashboard", tools.IC)
        # The dashboard opens in its own tab, as its bar item did.
        self.assertIn("/ops/dashboard/", tools.NEW_TAB)


if __name__ == "__main__":
    unittest.main()
