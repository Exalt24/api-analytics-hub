// @vitest-environment jsdom
/** A page that breaks says so plainly, offers to try again, and never shows the error's own text. */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import ErrorPage from "@/app/error";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("the error page", () => {
  it("offers to try again and keeps the error's text to itself", () => {
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    const retry = vi.fn();
    act(() => root.render(<ErrorPage error={new Error("relation tenant does not exist")} retry={retry} />));
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("This page could not be shown.");
    expect(host.textContent).not.toContain("relation tenant");
    act(() => host.querySelector("button")?.click());
    expect(retry).toHaveBeenCalledTimes(1);
    expect(host.querySelector('a[href="/"]')?.textContent).toBe("Back to the dashboard");
    act(() => root.unmount());
    host.remove();
  });
});
