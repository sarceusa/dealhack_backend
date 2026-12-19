"""SEC-01 groundwork: every route, the view behind it and how that view checks access.

Kinds of access:
- public: no sign-in, by design (PUBLIC says why for each one);
- seller link: the seller's secure link is resolved (api.seller_views.seller_view) before the view runs;
- deal: get_deal() / visible_deals(): the user must be able to see the deal, and changes need can_edit;
- admin: the brands the user administers (admin_orgs and the helpers built on it); owner: require_owner();
- listing examples: require_reference_access(); own account: listed in OWN_ACCOUNT (works on request.user only);
- staff only: Django's staff_member_required; django admin: Django's admin site (staff accounts only).

A check counts only when the view's own code calls it (read from its syntax tree, so a name in a comment, docstring or
string does not count). A signed-in view with no check, a public view not listed in PUBLIC, and a view outside api_view
without a staff check are flagged; api.tests_security keeps the list empty. `manage.py view_access` prints the table.
"""
import ast
import inspect
import textwrap

from django.urls import URLPattern, URLResolver, get_resolver

PUBLIC = {
    'api.views.me': 'says whether anyone is signed in and sets the CSRF cookie',
    'api.views.login_view': 'sign-in (password, then the MFA code when it is on)',
    'api.views.logout_view': 'sign-out',
    'api.views.password_forgot': 'gives the same answer whether or not the email has an account',
    'api.views.password_reset': "checks Django's signed, expiring reset token",
    'api.views.not_connected': 'answers 501 for API paths that do not exist',
    'dealhack.views.healthz': "the host's health check; answers only that the server is up",
    'api.fathom_views.fathom_webhook': "Fathom's new-call delivery; accepted only with a valid signature from the "
                                       "connection's own webhook secret, at most 5 minutes old",
    'api.fathom_views.call_connection_callback': 'where Google or Microsoft return the broker after consent; acts only on '
                                                 "a signed state at most 10 minutes old naming the broker who started it",
}
# Signed-in views that read or change only the signed-in user's own records (each must use request.user).
OWN_ACCOUNT = {
    'api.views.mfa_setup': "starts MFA set-up for the user's own account",
    'api.views.mfa_enable': "turns on MFA for the user's own account",
    'api.views.mfa_disable': "turns off MFA for the user's own account (password and code)",
    'api.console_views.notifications_list': "the user's own notifications",
    'api.console_views.notifications_read': "marks the user's own notifications read",
    'api.console_views.user_settings': "the user's own preferences",
    'api.fathom_views.fathom_connection': "the user's own Fathom connection (the key is never sent back)",
    'api.fathom_views.call_services': "the call services the user can book with and their own connected accounts (no tokens)",
    'api.fathom_views.call_connection': "connects or disconnects the user's own Google or Microsoft account",
    'api.fathom_views.fathom_sync': "imports the user's own Fathom calls",
    'api.fathom_views.meetings_list': "the user's own Fathom calls",
    'api.fathom_views.meeting_dismiss': "hides one of the user's own calls",
    'api.fathom_views.meeting_unfile': "takes one of the user's own calls off its deal",
    'api.fathom_views.booking_create': "books a call in the user's own calendar (a deal is checked with get_deal)",
    'api.fathom_views.booking_update': "changes one of the user's own booked calls",
    'api.fathom_views.booking_cancel': "cancels one of the user's own booked calls",
    'api.fathom_views.booking_ics': "the calendar file of one of the user's own booked calls",
    'api.fathom_views.booking_resend': "sends one of the user's own failed meeting invitations again",
}
CHECKS = [
    ('owner', {'require_owner'}),
    ('admin', {'admin_orgs', 'scoped_deals', 'scoped_emails', 'get_org', 'proposals_for'}),
    ('deal', {'get_deal', 'visible_deals'}),
    ('listing examples', {'require_reference_access'}),
]
STAFF_DECORATORS = {'staff_member_required'}


def routes(patterns=None, prefix=''):
    """(route, view) for every URL pattern, included ones too. Django's admin site is one row (view None)."""
    for pattern in get_resolver().url_patterns if patterns is None else patterns:
        if isinstance(pattern, URLResolver) and getattr(pattern, 'app_name', None) == 'admin':
            yield prefix + str(pattern.pattern), None
        elif isinstance(pattern, URLResolver):
            yield from routes(pattern.url_patterns, prefix + str(pattern.pattern))
        elif isinstance(pattern, URLPattern):
            yield prefix + str(pattern.pattern), pattern.callback


def _nonlocals(func):
    try:
        return inspect.getclosurevars(func).nonlocals
    except (TypeError, ValueError):
        return {}


def _function_node(func):
    """The syntax tree of a function's definition, or None when its source cannot be read."""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    except (OSError, TypeError, SyntaxError):
        return None
    return next((n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)


def _name(node):
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ''


def _called(node):
    """Names of the functions the body calls (not its decorators, comments or strings)."""
    return {_name(sub.func) for stmt in node.body for sub in ast.walk(stmt) if isinstance(sub, ast.Call)}


def _uses_request_user(node):
    return any(isinstance(sub, ast.Attribute) and sub.attr == 'user' and _name(sub.value) == 'request'
               for stmt in node.body for sub in ast.walk(stmt))


def _decorators(node):
    return {_name(d.func if isinstance(d, ast.Call) else d) for d in node.decorator_list}


def describe(view):
    """{name, kind, checks, flag} of one view. Outer decorators (ensure_csrf_cookie) are looked through."""
    if view is None:
        return {'name': 'django.contrib.admin', 'kind': 'django admin', 'checks': [], 'flag': ''}
    api, seller, func = None, False, view
    while func is not None:
        cells = _nonlocals(func)
        if api is None and 'methods' in cells and 'auth' in cells:
            api = cells
        seller = seller or 'writes' in cells
        func = getattr(func, '__wrapped__', None)
    inner = inspect.unwrap(view)
    name = f'{inner.__module__}.{inner.__qualname__}'
    node = _function_node(inner)
    called = _called(node) if node else set()
    checks = [kind for kind, helpers in CHECKS if called & helpers]
    flag = ''
    if name in PUBLIC:
        kind = 'public'
    elif api is None:
        if node is not None and _decorators(node) & STAFF_DECORATORS:
            kind = 'staff only'
        else:
            kind, flag = 'not api_view', 'not wrapped in api_view and no staff check (no sign-in check, no uniform errors)'
    elif api['auth'] is False:
        kind = 'seller link' if seller else 'public'
        if not seller:
            flag = 'public, but not listed in PUBLIC'
    elif checks:
        kind = checks[0]
    elif name in OWN_ACCOUNT:
        kind = 'own account'
        if node is None or not _uses_request_user(node):
            flag = 'listed in OWN_ACCOUNT, but does not use request.user'
    else:
        kind, flag = 'signed in', 'signed in, but no access check found (and not listed in OWN_ACCOUNT)'
    return {'name': name, 'kind': kind, 'checks': checks, 'flag': flag}


def inventory():
    """[{route, name, kind, checks, flag}] of every route the site serves."""
    return [{'route': route, **describe(view)} for route, view in routes()]
