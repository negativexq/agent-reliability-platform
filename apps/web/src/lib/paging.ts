import { keepPreviousData, useInfiniteQuery, type QueryKey } from "@tanstack/react-query";
import { api } from "./api";

/**
 * A server-paged list (`{ items, next_cursor }` endpoints). Loads the first page, and the next
 * one on `more.load()`. `data` has the shape <Query> expects: `items` are all loaded rows and
 * `first` is the first page as the server sent it (for extras such as `total` or `counts`).
 */
export type Paged<T = any> = {
  data?: { items: T[]; first: any };
  isLoading: boolean;
  error: unknown;
  isPlaceholderData?: boolean;
  more: { has: boolean; load: () => void; loading: boolean };
};

export function usePaged<T = any>(
  key: QueryKey,
  path: string,
  opts: { pageSize?: number; refetchInterval?: (items: T[]) => number | false; enabled?: boolean } = {},
): Paged<T> {
  const size = opts.pageSize ?? 50;
  const sep = path.includes("?") ? "&" : "?";
  const q = useInfiniteQuery({
    queryKey: [...key, "paged"],
    queryFn: ({ pageParam }) => api(`${path}${sep}limit=${size}${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : ""}`),
    initialPageParam: "" as string,
    getNextPageParam: (last: any) => last?.next_cursor || undefined,
    placeholderData: keepPreviousData,
    enabled: opts.enabled,
    refetchInterval: opts.refetchInterval
      ? (query) => opts.refetchInterval!(((query.state.data?.pages ?? []) as any[]).flatMap((p) => p.items ?? []))
      : undefined,
  });
  const pages = (q.data?.pages ?? []) as any[];
  return {
    data: q.data ? { items: pages.flatMap((p) => p.items ?? []), first: pages[0] } : undefined,
    isLoading: q.isLoading,
    error: q.error,
    isPlaceholderData: q.isPlaceholderData,
    more: { has: !!q.hasNextPage, load: () => void q.fetchNextPage(), loading: q.isFetchingNextPage },
  };
}
