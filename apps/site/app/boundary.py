from site_views import document_layout

from chano import Boundary
from chano_htmx import layout

boundary = Boundary(layouts=(layout(document_layout),))
