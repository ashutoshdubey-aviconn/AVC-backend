"""Who may call the APIs that used to answer without login (decided with the user 2026-12-03,
after the code review found 52 open APIs, e.g. /api/customer/ gave every customer's e-mail,
phone and address to anyone).

* ``SiteDataAccess`` - chart, saving, load, DG fuel and submetering APIs: a logged-in user;
  a customer user (types 4 / 5) only for a site of their own that is visible to them
  (``site_id`` / ``siteId`` / ``aisle_id`` in the request). Super Admin and Aviconn users
  (1-3) see every site, as before.
* ``SuperAdminOnly`` - lists that cover every site (pings, gateway ids, last entries, all DG
  alerts).
* ``ProvisioningAccess`` - the provisioning script's APIs (create customer / site / aisle /
  gateway): a Super Admin token, or the script's key in the ``Authorization`` header equal to
  ``PROVISIONING_API_KEY`` from ``.env`` (not set = token only). The key is never stored in code.

Kept open on purpose: login, token check, forgot / reset password, the DG fuel provider push
(``X-Interface-Id``) and the gateway overheat mail (throttled), whose callers have no account.
"""

import hmac
import logging

from django.conf import settings
from rest_framework.permissions import BasePermission

from wareApp.site_visibility import CUSTOMER_USER_TYPES
from wareApp.utility import as_id

logger = logging.getLogger(__name__)

ADMIN_USER_TYPES = frozenset({1, 2, 3})
SITE_KEYS = ("site_id", "siteId")


def _values(request, key):
    """Values of ``key`` in the query string and the body (JSON or form), skipping empty ones.

    Origin: Ashu
    """
    found = []
    for source in (getattr(request, "query_params", {}), getattr(request, "data", {})):
        try:
            value = source.get(key)
        except AttributeError:   # a JSON list body
            value = None
        if value not in (None, "", " "):
            found.append(value)
    return found


def user_site_ids(user):
    """Ids of the sites a customer user may see: their own (Customer) or the ones they manage
    (Customer Site Manager), without hidden sites.

    Origin: Ashu
    """
    from wareApp.models import Site

    if user.UserType == 5:
        sites = Site.objects.filter(customersitemanager__customer=user)
    else:
        sites = Site.objects.filter(customer=user)
    return set(sites.exclude(is_visible=False).values_list("id", flat=True))


class SiteDataAccess(BasePermission):
    """Logged in; customer users only for their own visible sites (see module docstring).

    Origin: Ashu
    """

    message = "You do not have access to this site."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if getattr(user, "UserType", None) not in CUSTOMER_USER_TYPES:
            return True
        from wareApp.models import AisleGroup

        wanted = {as_id(v) for key in SITE_KEYS for v in _values(request, key)}
        for aisle_id in _values(request, "aisle_id"):
            aisle = AisleGroup.objects.filter(id=as_id(aisle_id)).values("site_id", "virtual_siteID_id").first()
            wanted.add(None if aisle is None else (aisle["virtual_siteID_id"] or aisle["site_id"]))
        if not wanted:
            return True   # nothing site-specific asked (the view answers for the user)
        allowed = user_site_ids(user)
        if None in wanted or not wanted <= allowed:
            logger.warning("Site data refused: user=%s type=%s view=%s sites=%s",
                           user.id, user.UserType, type(view).__name__, sorted(map(str, wanted)))
            return False
        return True


class SuperAdminOnly(BasePermission):
    """Logged-in Super Admin (UserType 1).

    Origin: Ashu
    """

    message = "Only Super_Admin users can use this API."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and getattr(user, "UserType", None) == 1)


class ProvisioningAccess(BasePermission):
    """Super Admin token, or the provisioning script's key (see module docstring).

    Origin: Ashu
    """

    message = "Provisioning needs a Super_Admin login or the provisioning key."

    def has_permission(self, request, view):
        if SuperAdminOnly().has_permission(request, view):
            return True
        key = getattr(settings, "PROVISIONING_API_KEY", "") or ""
        given = request.META.get("HTTP_AUTHORIZATION", "") or ""
        if key and hmac.compare_digest(given.encode(), key.encode()):
            return True
        logger.warning("Provisioning refused: view=%s from=%s", type(view).__name__, request.META.get("REMOTE_ADDR"))
        return False
