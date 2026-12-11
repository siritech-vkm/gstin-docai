import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { ApiError } from "./api/client";
import { App } from "./App";
import { AuthGate } from "./AuthGate";
import { handleSignedOut, ME_KEY } from "./lib/session";
import "./index.css";

// A 401 while signed in means the session ended (expiry, revocation): drop cached data and
// re-check the session, which shows the sign-in page. A 401 while signed out (a failed login,
// the "me" check itself) is an ordinary error for the screen that made the request.
function onAuthError(err: unknown) {
  const signedIn = queryClient.getQueryData(ME_KEY) !== undefined;
  if (signedIn && err instanceof ApiError && err.status === 401) {
    handleSignedOut(queryClient);
  }
}

const queryClient: QueryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      // Don't retry client errors (403/404/422...): they won't fix themselves.
      retry: (count, err) => !(err instanceof ApiError && err.status < 500) && count < 2,
    },
  },
  queryCache: new QueryCache({ onError: onAuthError }),
  mutationCache: new MutationCache({ onError: onAuthError }),
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AuthGate>
          <App />
        </AuthGate>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
