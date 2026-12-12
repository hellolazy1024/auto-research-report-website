// @vitest-environment jsdom
import { useLayoutEffect } from "react";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import PublicContentSelection from "./PublicContentSelection";
import { AgentSelectionProvider } from "./AgentSelectionContext";
import { encodePublicAnchor, resolvePublicSelection, sourceIdentity } from "./public-content-source";

afterEach(() => { cleanup(); vi.unstubAllEnvs(); });

it("preserves immediate expansion after verification and resets it when the pinned version changes", async () => {
  vi.stubEnv("VITE_WORKBENCH_MODE", "enabled");
  const pending = { kind: "page" as const, id: "pending", version: "0".repeat(64) };
  const first = { kind: "page" as const, id: "topics-sample", version: "a".repeat(64) };
  const next = { ...first, version: "b".repeat(64) };
  const empty = new Map<string, string>(), blocks = new Map([["/blocks/0", "甲😀乙"]]);
  const target = (source: typeof first) => ({ dailyReportId: sourceIdentity(source), anchor: encodePublicAnchor("/blocks/0", 1, 2) });
  const initialSelection = resolvePublicSelection(first, blocks, target(first));
  const nextSelection = resolvePublicSelection(next, blocks, target(next));
  const openSelection = vi.fn();
  const root = document.createElement("main");
  root.textContent = "甲😀乙";
  document.body.append(root);

  function FirstInteraction({ ready, updated }: { ready: boolean; updated: boolean }) {
    // Lock the timing to the first committed trigger, before passive effects run.
    // A delayed authority reset must not erase an interaction with that new snapshot.
    useLayoutEffect(() => {
      if (ready) (screen.getByRole("button", { name: "展开选文面板" }) as HTMLButtonElement).click();
    }, [ready]);
    return <PublicContentSelection source={ready ? updated ? next : first : pending} blocks={ready ? blocks : empty}
      external={{ container: root, selection: ready ? updated ? nextSelection : initialSelection : null,
        message: "", onDismiss: vi.fn(), onMessage: vi.fn(), allowAI: true }}>{null}</PublicContentSelection>;
  }
  const app = (ready: boolean, updated = false) => <MemoryRouter>
    <AgentSelectionProvider value={{ openSelection }}><FirstInteraction ready={ready} updated={updated} /></AgentSelectionProvider>
  </MemoryRouter>;

  try {
    const view = render(app(false));
    await act(async () => { view.rerender(app(true)); });
    expect(screen.getByRole("button", { name: "展开选文面板" }).getAttribute("aria-expanded")).toBe("true");
    const panel = screen.getByRole("complementary", { name: "原文选取" });
    expect((within(panel).getByRole("button", { name: "放入AI助手" }) as HTMLButtonElement).disabled).toBe(false);
    expect(within(panel).getByLabelText("选取的原文").textContent).toBe("😀");

    await act(async () => { view.rerender(app(true, true)); });
    expect(screen.getByRole("button", { name: "展开选文面板" }).getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("complementary", { name: "原文选取" })).toBeNull();
    expect(openSelection).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "展开选文面板" }));
    fireEvent.click(screen.getByRole("button", { name: "放入AI助手" }));
    expect(openSelection).toHaveBeenCalledWith(expect.objectContaining(target(next)), "😀");
  } finally {
    root.remove();
  }
});
