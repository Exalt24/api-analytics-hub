import type { BrowserContext } from "@playwright/test";

/**
 * WebKit keeps no Secure cookie set over plain http, localhost included, and the portal under test is served that way (a deployment is https).
 * For WebKit only, each posted form is sent on from here: the cookies in the answer are put in the browser without that one attribute,
 * and the redirect is followed by the page (a route cannot answer with a redirect).
 */
export async function keepPortalCookies(context: BrowserContext, browserName: string, portal: string): Promise<void> {
  if (browserName !== "webkit") return;
  await context.route(`${portal}/**`, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    // Node cannot look up a name under localhost, so the request goes to localhost and says which portal it is for
    const at = new URL(route.request().url());
    const { host, hostname } = at;
    at.hostname = "localhost";
    const response = await route.fetch({ url: at.href, headers: { ...(await route.request().allHeaders()), host }, maxRedirects: 0 });

    for (const { name: header, value: line } of response.headersArray()) {
      if (header.toLowerCase() !== "set-cookie") continue;
      const [pair, ...attributes] = line.split(";").map((part) => part.trim());
      const name = pair.slice(0, pair.indexOf("="));
      const value = pair.slice(pair.indexOf("=") + 1);
      const attribute = (wanted: string) => attributes.find((a) => a.toLowerCase().startsWith(`${wanted}=`))?.slice(wanted.length + 1);
      const maxAge = attribute("max-age");
      const path = attribute("path") ?? "/";
      if (maxAge === "0") await context.clearCookies({ name, domain: hostname, path });
      else await context.addCookies([{ name, value, domain: hostname, path, httpOnly: true, sameSite: "Lax", expires: maxAge ? Math.floor(Date.now() / 1000) + Number(maxAge) : -1 }]);
    }

    const location = response.headers()["location"];
    if (!location) return route.fulfill({ response });
    const target = new URL(location, route.request().url()).href.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
    await route.fulfill({ status: 200, contentType: "text/html", body: `<!doctype html><meta http-equiv="refresh" content="0;url=${target}">` });
  });
}
