// @vitest-environment jsdom
import { cleanup, render, renderHook, screen, waitFor } from "@testing-library/react";
import { createElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import actualIndex from "../../../public/group-research/index.json";
import { useGroupData, useGroupIndex } from "./data";
import { useModSearchIndex } from "./search";
import type { GroupIndex } from "./types";
import GroupMods from "../../pages/GroupMods";

const { webcrypto } = await vi.importActual<{ webcrypto: Crypto }>("node:crypto");
const index = actualIndex as unknown as GroupIndex;
const snapshot = index.snapshots.find(row => row.snapshotId === index.currentSnapshotId)!;
const frozen = import.meta.glob<string>("../../../public/group-research/versions/*/bundle.json", { eager: true, query: "?raw", import: "default" });
// Frozen assets use LF in Git, including when the checkout converts them to CRLF.
const bundleText = Object.entries(frozen).find(([path]) => path.endsWith(snapshot.bundlePath!))![1].replace(/\r\n/g, "\n");

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

describe.each(["/", "/auto-research-report-website/"])("group JSON fetch caching under %s", base => {
  let fetcher: ReturnType<typeof vi.fn>;
  const indexUrl = base + "group-research/index.json";
  const bundleUrl = base + "group-research/" + snapshot.bundlePath;
  beforeEach(() => {
    vi.stubEnv("BASE_URL", base);
    vi.stubGlobal("crypto", webcrypto);
    fetcher = vi.fn().mockImplementation(async (url: string) => {
      if (url === indexUrl) return new Response(JSON.stringify(index), { status: 200 });
      if (url === bundleUrl) return new Response(bundleText, { status: 200 });
      throw new Error("Unexpected static URL: " + url);
    });
    vi.stubGlobal("fetch", fetcher);
  });

  it("revalidates the group index", async () => {
    const view = renderHook(() => useGroupIndex());
    await waitFor(() => expect(view.result.current.data).toEqual(index));
    expect(fetcher).toHaveBeenCalledExactlyOnceWith(indexUrl, { signal: expect.any(AbortSignal), cache: "no-cache" });
    const signal = fetcher.mock.calls[0][1].signal as AbortSignal;
    view.unmount();
    expect(signal.aborted).toBe(true);
  });

  it("publishes reader identity only after the requested bundle has passed verification", async () => {
    let resolveIndex!: (response: Response) => void;
    let resolveBundle!: (response: Response) => void;
    fetcher.mockImplementationOnce(() => new Promise<Response>(resolve => { resolveIndex = resolve; }));
    fetcher.mockImplementationOnce(() => new Promise<Response>(resolve => { resolveBundle = resolve; }));
    const requested = snapshot.aliases?.[0] || snapshot.snapshotId;
    const view = render(createElement(MemoryRouter, { initialEntries: ["/group-mods?snapshot=" + requested] }, createElement(GroupMods)));
    expect(screen.getByRole("status").textContent).toContain("正在核验");
    expect(view.container.querySelector("[data-public-reader-version]")).toBeNull();
    resolveIndex(new Response(JSON.stringify(index), { status: 200 }));
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
    expect(view.container.querySelector("[data-public-reader-version]")).toBeNull();
    resolveBundle(new Response(bundleText, { status: 200 }));
    await waitFor(() => expect(view.container.querySelector("[data-public-reader-version]")?.getAttribute("data-public-reader-version")).toBe(requested));
    const reader = view.container.querySelector("[data-public-reader-version]")!;
    expect(reader.getAttribute("data-public-reader-kind")).toBe("group");
    expect(reader.getAttribute("data-public-reader-id")).toBe("/group-mods");
    expect(screen.queryByText("正在核验并打开组内 MOD 数据…")).toBeNull();
  });

  it.each(["index-unavailable", "bundle-unavailable", "bundle-corrupt", "snapshot-missing", "snapshot-withdrawn"])("does not publish a reader version for %s", async failure => {
    const historical = index.snapshots.find(row => row.snapshotId !== snapshot.snapshotId)!;
    const responseIndex = failure === "snapshot-withdrawn" ? {...index, snapshots: index.snapshots.map(row => row.snapshotId === historical.snapshotId ? {...row, withdrawn: true} : row)} : index;
    fetcher.mockImplementation(async (url: string) => {
      if (url === indexUrl) return new Response(JSON.stringify(responseIndex), { status: failure === "index-unavailable" ? 503 : 200 });
      if (url === bundleUrl) return new Response(failure === "bundle-corrupt" ? bundleText + " " : bundleText, { status: failure === "bundle-unavailable" ? 404 : 200 });
      throw new Error("Unexpected static URL: " + url);
    });
    const requested = failure === "snapshot-missing" ? "f".repeat(64) : failure === "snapshot-withdrawn" ? historical.snapshotId : snapshot.snapshotId;
    const view = render(createElement(MemoryRouter, { initialEntries: ["/group-mods?snapshot=" + requested] }, createElement(GroupMods)));
    await screen.findByRole("alert");
    expect(screen.getByRole("heading", { name: "组内 MOD" })).toBeTruthy();
    expect(view.container.querySelector("[data-public-reader-version]")).toBeNull();
    expect(view.container.querySelector("[data-public-reader-kind]")).toBeNull();
  });

  it.each([null, index.currentSnapshotId, ...(snapshot.aliases||[])])("revalidates the index and caches the verified immutable bundle (requested=%s)", async requested => {
    const view = renderHook(() => useGroupData(requested));
    await waitFor(() => expect(view.result.current.bundle?.payloadSha256).toBe(index.currentSnapshotId));
    expect(view.result.current.error).toBeUndefined();
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(fetcher).toHaveBeenNthCalledWith(1, indexUrl, { signal: expect.any(AbortSignal), cache: "no-cache" });
    expect(fetcher).toHaveBeenNthCalledWith(2, bundleUrl, { signal: expect.any(AbortSignal), cache: "default" });
    const signals = fetcher.mock.calls.map(([, options]) => options.signal as AbortSignal);
    expect(signals.every(signal => !signal.aborted)).toBe(true);
    view.unmount();
    expect(signals.every(signal => signal.aborted)).toBe(true);
  });

  it("revalidates the enabled MOD search index", async () => {
    const view = renderHook(() => useModSearchIndex(true));
    await waitFor(() => expect(view.result.current.data).toEqual(index));
    expect(fetcher).toHaveBeenCalledExactlyOnceWith(indexUrl, { signal: expect.any(AbortSignal), cache: "no-cache" });
    const signal = fetcher.mock.calls[0][1].signal as AbortSignal;
    view.unmount();
    expect(signal.aborted).toBe(true);
  });

  it("does not fetch a disabled MOD search index", () => {
    renderHook(() => useModSearchIndex(false));
    expect(fetcher).not.toHaveBeenCalled();
  });
});
