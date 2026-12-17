import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { installMockApi } from "./app/api";
import "./styles/app.css";

async function bootstrap() {
  // MOCK only in `npm run dev` with VITE_ENABLE_MOCKS=true. Production builds always call the real API.
  if (import.meta.env.DEV && import.meta.env.VITE_ENABLE_MOCKS === "true") {
    const { createMockApi } = await import("./mocks/mockApi");
    installMockApi(createMockApi());
  }
  const rootElement = document.getElementById("root");
  if (!rootElement) {
    throw new Error("Root element #root not found");
  }
  createRoot(rootElement).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void bootstrap();
