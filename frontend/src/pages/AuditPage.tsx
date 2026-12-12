import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, unwrap } from "../api/client";
import { can, useMe } from "../lib/session";
import { Button, Card, ErrorBanner, PageHeader, Select, Spinner, Table, Td } from "../components/ui";

const PAGE = 50;
const ENTITY_TYPES = ["", "user", "session", "client", "gst_registration", "return_period", "firm"];

export function AuditPage() {
  const me = useMe();
  const [entityType, setEntityType] = useState("");
  const users = useQuery({
    queryKey: ["users"],
    queryFn: () => unwrap(api.GET("/api/v1/users")),
    enabled: can(me, "users.manage"),
  });
  const names = new Map((users.data ?? []).map((u) => [u.id, u.name]));

  const events = useInfiniteQuery({
    queryKey: ["audit", entityType],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      unwrap(
        api.GET("/api/v1/audit", {
          params: { query: { entity_type: entityType || undefined, before: pageParam, limit: PAGE } },
        }),
      ),
    getNextPageParam: (last) => (last.length === PAGE ? last[last.length - 1]?.id : undefined),
  });
  const rows = events.data?.pages.flat() ?? [];

  return (
    <>
      <PageHeader title="Audit log" subtitle="Append-only record of sign-ins and changes" />
      <Card>
        <div className="mb-3">
          <Select value={entityType} onChange={(e) => setEntityType(e.target.value)} className="w-56">
            {ENTITY_TYPES.map((t) => (
              <option key={t} value={t}>
                {t ? t.replace("_", " ") : "All entity types"}
              </option>
            ))}
          </Select>
        </div>
        <ErrorBanner error={events.error} />
        {events.isPending ? (
          <Spinner />
        ) : (
          <Table head={["When", "Who", "Action", "Entity", "Details", "IP"]} empty="No events.">
            {rows.map((e) => (
              <tr key={e.id} className="align-top">
                <Td className="whitespace-nowrap text-slate-600">{new Date(e.at).toLocaleString("en-IN")}</Td>
                <Td>{e.actor_user_id ? (names.get(e.actor_user_id) ?? e.actor_user_id.slice(0, 8)) : "system"}</Td>
                <Td className="font-mono text-xs">{e.action}</Td>
                <Td className="text-xs text-slate-600">{e.entity_type}</Td>
                <Td className="max-w-md font-mono text-xs break-all text-slate-600">
                  {Object.keys(e.metadata).length ? JSON.stringify(e.metadata) : ""}
                </Td>
                <Td className="text-xs text-slate-500">{e.ip}</Td>
              </tr>
            ))}
          </Table>
        )}
        {events.hasNextPage && (
          <div className="mt-3 text-center">
            <Button variant="secondary" disabled={events.isFetchingNextPage} onClick={() => events.fetchNextPage()}>
              Load older events
            </Button>
          </div>
        )}
      </Card>
    </>
  );
}
