import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./globals.css";

// T1 scope: no router, no query client yet (added in T2, chunk A2 part 2).
ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
