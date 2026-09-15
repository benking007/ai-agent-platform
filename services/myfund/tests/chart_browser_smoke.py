"""Browser probe called by the artifact-share tests; no database or live server.

Uses the host Playwright installation. All HTTP responses are fulfilled in memory
from the real TestClient response, including its sandbox and CSP headers.
"""

import json
import re
import sys

from playwright.sync_api import sync_playwright


def main():
    response = json.load(sys.stdin)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(
            viewport={"width": 900, "height": 800}, color_scheme="light"
        )
        requests = []
        errors = []

        def serve(route):
            requests.append(route.request.url)
            if route.request.url != "http://chart.test/report":
                route.abort()
                return
            route.fulfill(
                status=200, headers=response["headers"], body=response["body"]
            )

        context.route("**/*", serve)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://chart.test/report")
        page.wait_for_function(
            "document.querySelectorAll('.mf-chart-canvas canvas').length === 4"
        )
        charts = page.evaluate("""() => [...document.querySelectorAll('.mf-chart-canvas')].map(el => {
          const chart = echarts.getInstanceByDom(el), option = chart.getOption();
          return { type: option.series[0].type, points: option.series[0].data.length,
            tooltip: option.tooltip[0].renderMode, width: chart.getWidth() };
        })""")
        assert [chart["type"] for chart in charts] == [
            "line",
            "bar",
            "pie",
            "candlestick",
        ], charts
        assert all(
            chart["points"] == 2 and chart["tooltip"] == "richText" for chart in charts
        ), charts
        assert page.locator(".mf-chart-fallback:visible").count() == 0
        assert page.evaluate("window.untrustedExecuted === undefined")
        assert page.locator("h1").inner_text() == "图表正文"
        assert page.locator(".mf-chart-caption").count() == 4
        assert not errors, errors

        color_script = """() => echarts.getInstanceByDom(document.querySelector('.mf-chart-canvas'))
          .getOption().textStyle.color"""
        light = page.evaluate(color_script)
        page.emulate_media(color_scheme="dark")
        page.wait_for_function(
            """light => echarts.getInstanceByDom(document.querySelector('.mf-chart-canvas'))
          .getOption().textStyle.color !== light""",
            arg=light,
        )
        page.set_viewport_size({"width": 375, "height": 700})
        page.wait_for_function("""() => [...document.querySelectorAll('.mf-chart-canvas')].every(el =>
          echarts.getInstanceByDom(el).getWidth() <= 375 && echarts.getInstanceByDom(el).getWidth() > 0)""")
        assert requests == ["http://chart.test/report"], requests

        no_js = browser.new_context(java_script_enabled=False)
        no_js.route("**/*", serve)
        disabled_page = no_js.new_page()
        disabled_page.goto("http://chart.test/report")
        assert disabled_page.locator("noscript:visible").count() == 4
        assert disabled_page.locator(".mf-chart-fallback:visible").count() == 4
        assert disabled_page.locator("h1").inner_text() == "图表正文"
        no_js.close()

        response["body"] = re.sub(
            r'<script id="mf-echarts-runtime">.*?</script>',
            "",
            response["body"],
            flags=re.DOTALL,
        )
        page.reload()
        assert page.locator(".mf-chart-canvas").count() == 0
        assert page.locator(".mf-chart-fallback:visible").count() == 4
        assert page.locator("h1").inner_text() == "图表正文"
        assert not errors, errors
        browser.close()
    print(
        "4 chart types; CSP blocks untrusted script; zero external requests; responsive/dark/noscript/missing-runtime: passed"
    )


if __name__ == "__main__":
    main()
