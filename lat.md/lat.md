# Chano execution model

Chano turns a Python app tree into HTTP endpoints. Locally one ASGI app serves the whole tree; on Vercel, a request goes to a static file or a function that loads only its assigned routes and ancestors.

[[packages/chano/src/chano/routing.py#create_app|Local discovery]] and [[packages/chano/src/chano/routing.py#create_resolved_app|deployed function startup]] use the same [[packages/chano/src/chano/routing.py#_add_route|route registration]]. For a matched route, [[packages/chano/src/chano/app.py#Chano#_endpoint_call|dispatch]] checks the method and origin, selects the representation, resolves guards and inputs, then calls the handler. A typed result can become a rendered page; a raw response controls its own bytes.

- [[routing]] — Which URL does a folder own, and whose policies apply?
- [[handlers]] — Where do inputs come from, how do responses stream, and what appears in OpenAPI?
- [[representations]] — When does one handler return JSON, a full page, or an HTMX fragment?
- [[build]] — Which files, functions, and rewrites serve the deployed app?
- [[platform]] — How do queues, schedules, and workflows run outside public routing?
