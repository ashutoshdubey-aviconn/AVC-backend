"""APIs that used to answer without login (closed 2026-12-03, wareApp/api_access.py)."""

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from wareApp.models import CustomerInfo, CustomerSiteManager, Site, User


class ApiAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create(username="admin", UserType=1)
        self.cust = User.objects.create(username="cust", UserType=4, email="c@example.com")
        self.other = User.objects.create(username="other", UserType=4, email="o@example.com")
        self.manager = User.objects.create(username="mgr", UserType=5)
        self.mine = Site.objects.create(site_name="Mine", site_type=2, customer=self.cust)
        self.theirs = Site.objects.create(site_name="Theirs", site_type=2, customer=self.other)
        self.hidden = Site.objects.create(site_name="Hidden", site_type=2, customer=self.cust, is_visible=False)
        CustomerSiteManager.objects.create(customer=self.manager).associated_site.add(self.mine)
        CustomerInfo.objects.create(customer=self.cust, address="A")
        CustomerInfo.objects.create(customer=self.other, address="B")

    def client_for(self, user=None):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client

    def test_customer_list_needs_login_and_customers_see_only_themselves(self):
        self.assertEqual(self.client_for().get("/api/customer/").status_code, 401)
        self.assertEqual(len(self.client_for(self.admin).get("/api/customer/").json()["data"]), 2)
        rows = self.client_for(self.cust).get("/api/customer/").json()["data"]
        self.assertEqual([r["address"] for r in rows], ["A"])

    def test_site_data_needs_login_and_own_visible_site(self):
        url = "/api/hourlySavingData/"
        self.assertEqual(self.client_for().post(url, {"site_id": self.mine.id}, format="json").status_code, 401)
        for user, site, allowed in [
            (self.cust, self.mine, True), (self.cust, self.theirs, False), (self.cust, self.hidden, False),
            (self.manager, self.mine, True), (self.manager, self.theirs, False), (self.admin, self.theirs, True),
        ]:
            code = self.client_for(user).post(url, {"site_id": site.id}, format="json").status_code
            self.assertEqual(code != 403, allowed, (user.username, site.site_name, code))
        # siteId in the query string counts too.
        code = self.client_for(self.cust).post(f"/api/getPowerSrcDistData/?siteId={self.theirs.id}", {}, format="json").status_code
        self.assertEqual(code, 403)

    def test_lists_of_every_site_are_super_admin_only(self):
        for url in ("/api/siteConsumptionPingsMosquitto/", "/api/siteCeleryPings/", "/api/dgFuelAlerts/"):
            self.assertEqual(self.client_for(self.cust).post(url, {}, format="json").status_code, 403, url)
            self.assertNotIn(self.client_for(self.admin).post(url, {}, format="json").status_code, (401, 403), url)
        # Real token header (force_authenticate would skip a view's own authentication settings).
        from rest_framework.authtoken.models import Token
        token = Token.objects.create(user=self.admin).key
        for url in ("/api/siteConsumptionPingsMosquitto/", "/api/siteCeleryPings/", "/api/dgFuelAlerts/"):
            code = APIClient().post(url, {}, format="json", HTTP_AUTHORIZATION=f"Token {token}").status_code
            self.assertNotIn(code, (401, 403), url)

    @override_settings(PROVISIONING_API_KEY="test-provisioning-key")
    def test_provisioning_needs_super_admin_or_the_key(self):
        url = "/api/fetchAllCustomers/"
        self.assertIn(self.client_for().get(url).status_code, (401, 403))
        self.assertIn(self.client_for().get(url, HTTP_AUTHORIZATION="wrong").status_code, (401, 403))
        self.assertEqual(self.client_for(self.cust).get(url).status_code, 403)
        self.assertEqual(self.client_for().get(url, HTTP_AUTHORIZATION="test-provisioning-key").status_code, 200)
        self.assertEqual(self.client_for(self.admin).get(url).status_code, 200)

    @override_settings(PROVISIONING_API_KEY="")
    def test_provisioning_without_a_key_is_token_only(self):
        self.assertIn(self.client_for().get("/api/fetchAllCustomers/", HTTP_AUTHORIZATION="").status_code, (401, 403))

    def test_login_and_gateway_endpoints_stay_open(self):
        self.assertNotIn(self.client_for().post("/api/login/", {"username": "x", "password": "y"}, format="json").status_code, (401, 403))
        self.assertNotIn(self.client_for().post("/api/temp/dispatch/mail/", {}, format="json").status_code, (401, 403))


class BadInputTests(TestCase):
    """Missing or text ids / dates answer 400 or 404, not 500 (2026-12-03 review)."""

    def test_bad_ids_and_dates(self):
        client = APIClient()
        client.force_authenticate(User.objects.create(username="su", UserType=1))
        for url, body in [
            ("/api/alarmList/", {}), ("/api/alarmList/", {"siteId": "abc"}),
            ("/api/getSiteDailyConsumptionData/", {"site_id": "abc"}),
            ("/api/getSiteDailyConsumptionData/", {"site_id": 999999}),
            ("/api/getSiteHourlyConsumptionData/", {"site_id": 1, "date": "abc"}),
            ("/api/getDailyPowerSrcDistDataTime/", {}), ("/api/getHourlyPowerSrcDistDataTime/", {"date": "x"}),
            ("/api/hourlySavingData/", {"site_id": "abc"}), ("/api/snapshot/", {"user_id": "abc"}),
            ("/api/baselineSetup/", {"site_id": "abc"}), ("/api/consumptionSpikeSpread/", {"site_id": "abc"}),
            ("/api/listPowerSource/test/", {"site_id": "abc"}), ("/api/submeteringSnapshot/", {"site_id": "abc"}),
        ]:
            code = client.post(url, body, format="json").status_code
            self.assertIn(code, (400, 404), (url, body, code))
        self.assertEqual(client.get("/api/meter-disconnections/", {"site_id": "abc"}).status_code, 400)
