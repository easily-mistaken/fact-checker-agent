import { BrowserRouter, Route, Routes } from "react-router";
import { DesignPage } from "./pages/DesignPage";
import { HomePage } from "./pages/HomePage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { PageShell } from "./pages/PageShell";
import { ResultPage } from "./pages/ResultPage";

/**
 * React Router in declarative (library) mode. Frontend routes never reuse an API path (`/articles`,
 * `/health`) or `/assets`: `factcheck serve` answers those with JSON (spec 0013, AC-14).
 */
export function App() {
  return (
    <BrowserRouter>
      <PageShell>
        <Routes>
          <Route path="/" element={<HomePage />} />
          <Route path="/check/:id" element={<ResultPage />} />
          <Route path="/design" element={<DesignPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Routes>
      </PageShell>
    </BrowserRouter>
  );
}
