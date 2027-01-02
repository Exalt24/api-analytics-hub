// @vitest-environment jsdom
/** A change that takes a campaign or a brand out of approval says so before it is saved. */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TextingPanel } from "@/components/TextingPanel";

const server = vi.hoisted(() => ({ me: vi.fn(), texting: vi.fn(), changeCampaign: vi.fn(), changeBrand: vi.fn(), countSegments: vi.fn() }));
vi.mock("@/lib/api", async (original) => {
  const real = await original<typeof import("@/lib/api")>();
  return { ...real, api: { ...real.api, ...server } };
});
vi.mock("next/link", () => ({ default: (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a {...props} /> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
const campaign = { campaign_id: "order-updates", brand_id: "acme", use_case: "order updates", marketing: false, status: "approved", opt_out_reply: "No more texts.", help_reply: "Call 555-0100." };

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("apiKey", "aah_admin_key_1");
  for (const mock of Object.values(server)) mock.mockReset();
  server.me.mockResolvedValue({ role: "admin", account: "Alpha Outfitters", slug: "alpha", downloads: true });
  server.texting.mockResolvedValue({ can_send: true, brands: [{ brand_id: "acme", type: "standard", status: "verified", tax_id: "12-3" }], campaigns: [campaign], numbers: [], opt_ins: 0, opt_outs: 0, consents: [], messages: [], inbound: [], older_texts: false, older_replies: false });
  server.countSegments.mockResolvedValue({ segments: 1, encoding: "gsm7" });
  server.changeCampaign.mockResolvedValue({ status: "pending" });
  server.changeBrand.mockResolvedValue({ status: "pending" });
  window.scrollBy = vi.fn() as unknown as typeof window.scrollBy;
  Element.prototype.scrollIntoView = () => undefined;
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  document.getElementById("announcer")?.remove();
});

const wait = () => act(async () => new Promise((done) => setTimeout(done, 60)));
const mount = async () => {
  await act(async () => root.render(<TextingPanel />));
  await wait();
};
const form = (name: string) => host.querySelector<HTMLFormElement>(`form[aria-label="${name}"]`)!;
const send = async (name: string) => {
  await act(async () => form(name).requestSubmit());
  await wait();
};

describe("a change that loses an approval", () => {
  it("is said before a campaign is saved, and saved on the second press", async () => {
    await mount();
    form("Edit campaign order-updates").querySelector<HTMLInputElement>('[name="use"]')!.value = "order and pickup updates";
    await send("Edit campaign order-updates");
    expect(server.changeCampaign).not.toHaveBeenCalled();
    expect(host.textContent).toContain("sets the campaign back to pending");
    await send("Edit campaign order-updates");
    expect(server.changeCampaign).toHaveBeenCalledTimes(1);
  });

  it("is not asked about a reply's wording, which keeps the approval", async () => {
    await mount();
    form("Edit campaign order-updates").querySelector<HTMLTextAreaElement>('[name="help"]')!.value = "Call 555-0199.";
    await send("Edit campaign order-updates");
    expect(server.changeCampaign).toHaveBeenCalledTimes(1);
  });

  it("is said before a brand's tax id is changed", async () => {
    await mount();
    form("Edit brand acme").querySelector<HTMLInputElement>('[name="tax"]')!.value = "12-4";
    await send("Edit brand acme");
    expect(server.changeBrand).not.toHaveBeenCalled();
    expect(host.textContent).toContain("sets the brand back to pending");
    await send("Edit brand acme");
    expect(server.changeBrand).toHaveBeenCalledTimes(1);
  });
});
