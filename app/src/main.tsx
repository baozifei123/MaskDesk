import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { QuickHudApp } from "./components/QuickHudApp";
import { ToastOverlayApp } from "./components/ToastOverlayApp";
import "./index.css";

const params = new URLSearchParams(window.location.search);
const view = params.get("view");

const RootView: React.FC = () => {
  if (view === "hud") return <QuickHudApp />;
  if (view === "toast") return <ToastOverlayApp />;
  return <App />;
};

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <RootView />
  </React.StrictMode>
);
