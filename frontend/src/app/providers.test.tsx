import { expect, it, vi } from "vitest";
import { act, render } from "@testing-library/react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { Providers } from "@/app/providers";
import { signalAuthLost } from "@/lib/auth-events";

it("forgets every cached answer when the session ends", () => {
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  let client: QueryClient | undefined;
  function Probe() {
    client = useQueryClient();
    return null;
  }
  render(
    <Providers>
      <Probe />
    </Providers>,
  );
  client!.setQueryData(["w1", "secret"], "yanıt");
  act(() => signalAuthLost());
  expect(client!.getQueryCache().getAll()).toEqual([]);
  vi.unstubAllGlobals();
});
