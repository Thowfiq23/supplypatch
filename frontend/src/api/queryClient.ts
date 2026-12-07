import { QueryClient } from "@tanstack/react-query";

/**
 * Shared TanStack Query cache.
 *
 * ``staleTime`` matches the 10-second freshness budget in
 * ``docs/SECURITY_AND_PERF.md`` so rapid NOC navigation does not stampede the
 * backend while operators click between incidents.
 */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
    mutations: {
      retry: false,
    },
  },
});
