import { useQuery } from "@tanstack/react-query";
import { api, call } from "./api";
import { useSession } from "./session";

/** The name (or e-mail) of an organisation member by subject id; ``undefined`` for anyone the
 * members list does not have, so that callers never have to show a raw id. */
export function useMemberName(enabled = true): (id: string) => string | undefined {
  const { orgId } = useSession();
  const members = useQuery({
    queryKey: ["members", orgId],
    queryFn: () => call(api.GET("/v1/members")),
    enabled,
  });
  return (id) => {
    const member = members.data?.items.find((m) => m.user_sub === id);
    return member ? member.display_name || member.email : undefined;
  };
}
