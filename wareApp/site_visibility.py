"""Site.is_visible: customer users only see visible sites (decided 2026-12-02).

Customer (UserType 4) and Customer Site Manager (5) users do not see a site whose
``is_visible`` is false: it is left out of their site list, the customer totals, the customer
alarm list and graph, and the site switch, and its details are refused. Super Admin and the
Aviconn users (1-3) see every site. An empty value counts as visible (migration 0124 set
every empty one to true; new sites default to true).

Main never used the field (checked 2026-12-02): 40 live sites had it empty.
"""

CUSTOMER_USER_TYPES = frozenset({4, 5})


def hides_hidden_sites(user):
    """True when ``user`` is a customer user, who must not see hidden sites.

    Origin: Ashu
    """
    return getattr(user, "UserType", None) in CUSTOMER_USER_TYPES


def visible_sites(queryset, user, field=""):
    """``queryset`` without hidden sites when ``user`` is a customer user. ``field``: the path to
    the site when the queryset is not of sites (e.g. "site_id" for alarms).

    Origin: Ashu
    """
    if not hides_hidden_sites(user):
        return queryset
    return queryset.exclude(**{f"{field}__is_visible" if field else "is_visible": False})


def can_see(site, user):
    """False only for a customer user and a hidden site.

    Origin: Ashu
    """
    return not (hides_hidden_sites(user) and getattr(site, "is_visible", None) is False)
