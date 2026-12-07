import "@fontsource/ibm-plex-mono/latin-400.css";
import "@fontsource/ibm-plex-mono/latin-500.css";
import "@fontsource/ibm-plex-sans/latin-400.css";
import "@fontsource/ibm-plex-sans/latin-500.css";
import "@fontsource/ibm-plex-sans/latin-600.css";

import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { queryClient } from "@/api/queryClient";
import App from "@/App";

import "./index.css";

const rootElement = document.getElementById("root");

if (rootElement === null) {
  throw new Error("Unable to boot SupplyPatch: #root element was not found.");
}

const configuredTitle = import.meta.env.VITE_APP_TITLE?.trim();
if (configuredTitle !== undefined && configuredTitle.length > 0) {
  document.title = configuredTitle;
}

createRoot(rootElement).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  </StrictMode>,
);
