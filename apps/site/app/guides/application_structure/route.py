from docs_content import Page, load_page
from site_views import article_view

from chano import Prerender, RouteConfig, represent_html
from chano.status import OK

route = RouteConfig(cache=Prerender())


@represent_html(article_view)
def GET() -> OK[Page]:
    return OK(load_page(__file__))
