import { apiClient, type DataGuardApiClient } from "../api/client";

/** Public surface of the typed client used by pages. */
export type ApiLike = Omit<DataGuardApiClient, never>;

let impl: ApiLike = apiClient;
let mock = false;

/** Dev/test only: main.tsx swaps in the MOCK client when VITE_ENABLE_MOCKS=true in `npm run dev`. */
export function installMockApi(mockImpl: ApiLike) {
  impl = mockImpl;
  mock = true;
}

export function isMockMode(): boolean {
  return mock;
}

export const api: ApiLike = new Proxy({} as ApiLike, {
  get(_target, key: string | symbol) {
    const value = (impl as unknown as Record<string | symbol, unknown>)[key];
    return typeof value === "function" ? (value as (...a: unknown[]) => unknown).bind(impl) : value;
  },
});
