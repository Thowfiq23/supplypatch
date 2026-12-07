import type { ReactElement } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { Layout } from "@/components/Layout";
import { AuditLog } from "@/pages/AuditLog";
import { ChaosLab } from "@/pages/ChaosLab";
import { ControlTower } from "@/pages/ControlTower";
import { DlqInspector } from "@/pages/DlqInspector";
import { Runbooks } from "@/pages/Runbooks";
import { ScaffoldPage } from "@/pages/ScaffoldPage";
import { TriageConsole } from "@/pages/TriageConsole";

/** Application router and persistent NOC shell composition. */
export default function App(): ReactElement {
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<ControlTower />} />
          <Route path="chaos" element={<ChaosLab />} />
          <Route path="incidents" element={<Navigate to="/" replace />} />
          <Route path="incidents/:id" element={<TriageConsole />} />
          <Route path="dlq" element={<DlqInspector />} />
          <Route path="runbooks" element={<Runbooks />} />
          <Route path="audit" element={<AuditLog />} />
          <Route
            path="*"
            element={
              <ScaffoldPage
                code="ERR-404"
                title="Signal lost"
                description="The requested route is not registered in this control tower build."
                routePath="unknown"
                task="Return via primary navigation"
                surfaces={[]}
                notFound
              />
            }
          />
        </Route>
      </Routes>
    </BrowserRouter>
  );
}
