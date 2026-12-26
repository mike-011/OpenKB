import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import { createHashRouter } from "react-router"
import { RouterProvider } from "react-router/dom"
import App from "./App"
import { ThemeProvider } from "@/lib/theme"
import { LanguageProvider } from "@/lib/language"
import "./lib/i18n"
import "./index.css"

// A data router: only that can hold back a navigation (useUnsavedText).
const router = createHashRouter([{ path: "*", element: <App /> }])

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <LanguageProvider>
      <ThemeProvider>
        <RouterProvider router={router} />
      </ThemeProvider>
    </LanguageProvider>
  </StrictMode>,
)
