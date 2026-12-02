"""Site.is_visible: customer users don't see hidden sites; Super Admin sees all (2026-12-02)."""

from datetime import datetime
from importlib import import_module

from django.apps import apps
from django.test import TestCase
from rest_framework.test import APIClient

from wareApp.models import AlarmNotifications, CustomerSiteManager, Site, User
from wareApp.site_visibility import can_see, hides_hidden_sites


class SiteVisibilityTests(TestCase):
    def setUp(self):
        self.customer = User.objects.create(username="Cust", UserType=4)
        self.manager = User.objects.create(username="Mgr", UserType=5)
        self.admin = User.objects.create(username="Admin", UserType=1)
        live = datetime(2026, 11, 1)
        self.shown = Site.objects.create(site_name="Shown", site_type=2, customer=self.customer,
                                         is_live=True, live_date=live, baseline_date=live)
        self.hidden = Site.objects.create(site_name="Hidden", site_type=2, customer=self.customer,
                                          is_live=True, live_date=live, baseline_date=live, is_visible=False)
        self.metering = Site.objects.create(site_name="WHTM", site_type=1, customer=self.customer, is_visible=False)
        link = CustomerSiteManager.objects.create(customer=self.manager)
        link.associated_site.add(self.shown, self.hidden)
        for site in (self.shown, self.hidden, self.hidden):
            AlarmNotifications.objects.create(site_id=site, Alarm_type=7, Alarm_priority=0, user_level=2,
                                              is_active=True)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def site_names(self, response):
        return [s["site_name"] for s in response.json()["site"]]

    def test_rule(self):
        self.assertTrue(hides_hidden_sites(self.customer) and hides_hidden_sites(self.manager))
        self.assertFalse(hides_hidden_sites(self.admin))
        self.assertFalse(can_see(self.hidden, self.customer))
        self.assertTrue(can_see(self.hidden, self.admin))
        self.assertTrue(can_see(Site(is_visible=None), self.customer))   # empty counts as visible
        self.assertTrue(Site.objects.create(site_name="New", site_type=2).is_visible)   # default

    def test_site_list(self):
        self.assertEqual(self.site_names(self.client_for(self.customer).post(
            "/api/getCustomerSites/", {"id": self.customer.id}, format="json")), ["Shown"])
        self.assertEqual(self.site_names(self.client_for(self.manager).post(
            "/api/getCustomerSites/", {"id": self.manager.id}, format="json")), ["Shown"])
        # Super Admin opening the customer's page sees every site.
        self.assertEqual(self.site_names(self.client_for(self.admin).post(
            "/api/getCustomerSites/", {"id": self.customer.id}, format="json")), ["Shown", "Hidden", "WHTM"])

    def test_site_details_refused_for_customers(self):
        self.assertEqual(self.client_for(self.customer).post(
            "/api/site-details/", {"siteId": self.hidden.id}, format="json").status_code, 404)
        self.assertEqual(self.client_for(self.customer).post(
            "/api/site-details/", {"siteId": self.shown.id}, format="json").status_code, 200)
        self.assertEqual(self.client_for(self.admin).post(
            "/api/site-details/", {"siteId": self.hidden.id}, format="json").status_code, 200)

    def test_alarm_list_and_graph(self):
        rows = self.client_for(self.customer).post(
            "/api/alarmListOnCustomerPage/", {"id": self.customer.id}, format="json").json()["data"]
        self.assertEqual([r["site_id"] for r in rows], [self.shown.id])
        graph = self.client_for(self.customer).post(
            "/api/getCustAlarmGraph/", {"id": self.customer.id}, format="json").json()["Data"]
        self.assertEqual(graph[0]["data"], [1])
        graph = self.client_for(self.admin).post(
            "/api/getCustAlarmGraph/", {"id": self.customer.id}, format="json").json()["Data"]
        self.assertEqual(graph[0]["data"], [3])

    def test_site_switch(self):
        data = self.client_for(self.customer).post(
            "/api/switchSiteDashboard/", {"customer_id": self.customer.id, "site_id": self.shown.id},
            format="json").json()["data"]
        self.assertEqual(data, [])   # the WH-metering site is hidden
        data = self.client_for(self.admin).post(
            "/api/switchSiteDashboard/", {"customer_id": self.customer.id, "site_id": self.shown.id},
            format="json").json()["data"]
        self.assertEqual([d["site_name"] for d in data], ["WHTM"])

    def test_customer_totals_leave_hidden_sites_out(self):
        response = self.client_for(self.customer).post(
            "/api/customerSnapShotEnergySavingApi/", {"id": self.customer.id, "user_type": 4}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["alarms"], 1)   # only the shown site's alarm

    def test_migration_makes_empty_visible(self):
        Site.objects.filter(pk=self.shown.pk).update(is_visible=None)
        import_module("wareApp.migrations.0124_site_visible_default").empty_means_visible(apps, None)
        self.assertEqual(
            dict(Site.objects.filter(customer=self.customer).values_list("site_name", "is_visible")),
            {"Shown": True, "Hidden": False, "WHTM": False})
