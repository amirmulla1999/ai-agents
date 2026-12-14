import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { App } from "./App";
import { ensureCsrfToken } from "./api/client";
import { ErrorBoundary, installErrorReporting } from "./components/ErrorBoundary";
import "./index.css";
import { startTheme } from "./theme";

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false, staleTime: 10_000 } },
});

installErrorReporting();
startTheme(); // public/theme-init.js already applied it; this keeps it in step with the OS and other tabs

// The CSRF cookie must exist before the first state-changing request.
ensureCsrfToken().finally(() => {
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <ErrorBoundary>
            <App />
          </ErrorBoundary>
        </BrowserRouter>
      </QueryClientProvider>
    </StrictMode>,
  );
});
