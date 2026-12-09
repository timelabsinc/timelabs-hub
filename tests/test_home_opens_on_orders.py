"""Opening Labs OS at a plain /ops/ lands on the Orders list (hub_shell.OPEN_ON_ORDERS)."""
import inspect
import unittest

import access_store
import hub_shell


class HomeOpensOnOrders(unittest.TestCase):
    def test_script_sits_in_home_head_once(self):
        self.assertEqual(inspect.getsource(hub_shell.page).count("{OPEN_ON_ORDERS}"), 1)

    def test_only_a_plain_home_address_moves(self):
        script = hub_shell.OPEN_ON_ORDERS
        self.assertIn("l.pathname!=='/ops/'||l.hash", script)
        self.assertIn("l.replace('/ops/order-form.html'+l.search)", script)
        # A role bounced back from Orders arrives with Home as its referrer.
        self.assertIn("r===l.origin+'/ops/'", script)

    def test_every_role_that_lands_on_home_can_open_orders(self):
        for name, spec in access_store.ROLES.items():
            if spec["home"] == "/ops/":
                self.assertTrue(spec["tools"] == "*" or "orders" in spec["tools"], name)


if __name__ == "__main__":
    unittest.main()
