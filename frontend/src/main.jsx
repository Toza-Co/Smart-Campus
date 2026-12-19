import React from "react";
import ReactDOM from "react-dom/client";

import App from "./app/App";
import { AuthProvider } from "./context/AuthContext";
import "./features/academic-companion/styles/experience.scss";
import "./styles/global.scss";
import "./styles/layout.scss";
import "./features/academic-companion/styles/academic.scss";
import "./features/academic-companion/styles/chat.scss";
import "./styles/mobile.scss";
import "./styles/theme.scss";

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <AuthProvider>
      <App />
    </AuthProvider>
  </React.StrictMode>
);