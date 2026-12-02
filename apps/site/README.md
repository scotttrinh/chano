# Chano documentation site

`chanochano.com` is a Chano app built with the workspace versions of `chano` and `chano-htmx`. The landing page, guides, and reference pages ship as complete HTML documents with ordinary links. Reading or navigating the site does not require JavaScript.

## Develop and build

From the repository root, start the development server:

```sh
cd apps/site && uv run --package chano-docs uvicorn site_dev:create_app --factory --reload --reload-include '*.md'
```

Chano matches paths literally: stock `chano dev` serves `/guides` and `/reference`, but not the legacy `/guides/` and `/reference/` links. In production, `trailingSlash = false` in the [root Vercel configuration](../../vercel.toml) redirects trailing-slash URLs at the platform level. Locally, [site_dev.py](site_dev.py) mirrors that behavior for just those two links: it registers Chano routes that return a 308 to the slashless index and preserve the query string.

To build exactly as Vercel does, start at the repository root:

```sh
cd apps/site && uv run --locked --python 3.14.10 --package chano-docs --no-dev chano build --output ../../.vercel/output
```

The output belongs at the **repository root**. Deploy the full `.vercel/output` (routing configuration, static files, and functions), not just its `static/` directory. Keep Vercel’s Root Directory at the repository root and leave the dashboard Output Directory override unset.

## Add an article

1. Add a literal route package for the public URL, following [the getting-started route](app/guides/getting_started/route.py). For `/guides/my-guide`, create `app/guides/my_guide/route.py` and a sibling `boundary.py` with `boundary = Boundary(segment="my-guide")` to expose the hyphenated slug. Keep `route = RouteConfig(cache=Prerender())` and a single `@represent_html` view on the GET.
2. Add a sibling `content.md` next to `route.py` (for example, `app/guides/my_guide/content.md`). Copy the frontmatter from a neighboring article. `order`, then `nav_title`, determine its place in the section sidebar and previous/next links. H2 headings populate the on-page table of contents. Keep existing heading IDs stable for bookmarked links. A `content.md` file alone does not publish a URL.
3. Use `docs_content.py` for page data and `site_views.py` for presentation. The root `app/boundary.py` supplies the shared document layout; the stylesheet is `public/site.css`, served at `/site.css`.
4. Update `tests/inventory.json` for the new public page. From the repository root run `uv run pytest apps/site/tests` to check the page, links, and navigation against development responses and built HTML.

## Verify the cutover before merging

Use the existing Vercel project’s **commit-specific Git preview**. Check the deployment SHA and log for the root build command above. A moving branch URL or a prebuilt upload cannot confirm that Vercel built the final checkout. For a protected preview, use authenticated `vercel curl` against the deployment URL; keep protection enabled.

- Check all 13 documents. Follow `/guides/` and `/reference/` through any redirect to the right index. Confirm `/site.css` returns CSS and an unknown path returns 404.
- On `/guides/getting-started`, compare GET with `Accept: */*` and with `Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8`. Both must return 200, `text/html`, and the same complete article. The first uses the static file; the second uses the shared snapshot function. Repeat with HEAD and require empty bodies.
- Open the home page and a long article at desktop and mobile widths. Navigate directly to `/guides/getting-started#configure-pyproject-toml` and check that the browser lands on the heading.

Record the SHA, deployment URL, and results on the PR before merging. If a check fails, repeat on the corrected commit’s preview.
