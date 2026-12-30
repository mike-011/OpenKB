import { useState } from "react"
import { Routes, Route, useLocation, useParams } from "react-router"
import { useTranslation } from "react-i18next"
import { Menu } from "lucide-react"
import { MotionConfig } from "motion/react"
import AppSidebar from "@/components/AppSidebar"
import ConnectionDialog from "@/components/ConnectionDialog"
import ErrorBoundary from "@/components/ErrorBoundary"
import TitleBar from "@/components/TitleBar"
import { ThemeToggle } from "@/lib/theme"
import { LanguageToggle } from "@/lib/language"
import { cn } from "@/lib/utils"
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet"
import { useIsMobile } from "@/hooks/use-mobile"
import { Toaster } from "@/components/ui/sonner"
import Home from "@/pages/Home"
import ChatSession from "@/pages/ChatSession"
import KbList from "@/pages/KbList"
import KbDetail from "@/pages/KbDetail"
import Settings from "@/pages/Settings"

/** Remount KbDetail per KB so its page/tree state resets cleanly on nav. */
function KbDetailRoute() {
  const { id = "" } = useParams()
  return <KbDetail key={id} />
}

export default function App() {
  const { t } = useTranslation("common")
  const location = useLocation()
  const isMobile = useIsMobile()
  // Any navigation closes the side bar, also Back to the entry it was opened on.
  const [menuOpen, setMenuOpen] = useState(false)
  // The key alone is not enough: all addresses typed by hand have the same one.
  const place = `${location.key} ${location.pathname}${location.search}`
  const [shownPlace, setShownPlace] = useState(place)
  if (shownPlace !== place) {
    setShownPlace(place)
    setMenuOpen(false)
  }

  const isDesktopShell =
    typeof (window as { __OPENKB_DESKTOP__?: unknown }).__OPENKB_DESKTOP__ !== "undefined"

  return (
    <MotionConfig reducedMotion="user">
      <div className="ambient-ground h-screen w-screen flex overflow-hidden">
        {isDesktopShell && (
          <div className="absolute top-0 inset-x-0 z-50">
            <TitleBar />
          </div>
        )}
        <ErrorBoundary>
          <div className="flex flex-1 min-h-0 w-full">
            {isMobile ? (
              <Sheet open={menuOpen} onOpenChange={setMenuOpen}>
                <SheetContent side="left" aria-describedby={undefined} className="w-auto gap-0 border-0 bg-transparent shadow-none">
                  <SheetTitle className="sr-only">{t("nav.menu")}</SheetTitle>
                  <AppSidebar className="bg-background" />
                </SheetContent>
              </Sheet>
            ) : (
              <AppSidebar />
            )}
            <main className="relative flex-1 min-w-0 flex flex-col overflow-hidden">
              {/* Global floating chrome cluster: overlays content on every route
                  (not the sidebar). It owns a reserved top-right "chrome lane"
                  (~112px from main's right edge) for the theme and language
                  buttons. Page-level right-anchored controls reserve that lane
                  with `md:pr-28` so they always clear the pill — see KbList's
                  header row and KbDetail's gear row. Clears the desktop TitleBar
                  via a top offset. Below 768px it is a row of its own above the
                  page, with the button for the side bar. */}
              <div
                className={cn(
                  "shrink-0 flex items-center gap-1 px-3 pt-2 md:absolute md:right-3 md:z-40 md:rounded-full md:glass md:px-1 md:py-1",
                  isDesktopShell ? "mt-8 md:mt-0 md:top-10" : "md:top-2.5",
                )}
              >
                {isMobile && (
                  <button
                    type="button"
                    onClick={() => setMenuOpen(true)}
                    aria-label={t("nav.menu")}
                    title={t("nav.menu")}
                    className="mr-auto grid h-8 w-8 place-items-center rounded-lg text-muted-foreground hover:text-foreground transition-colors"
                  >
                    <Menu className="w-5 h-5" />
                  </button>
                )}
                <ThemeToggle className="text-muted-foreground hover:text-foreground transition-colors" />
                <LanguageToggle className="text-muted-foreground hover:text-foreground transition-colors" />
              </div>
              <div className="flex-1 min-h-0">
                <Routes>
                  <Route path="/" element={<Home />} />
                  {/* No key={id}: ChatSession must NOT remount when runTurn adopts a
                      real session id mid-turn (the new→/chat/<sid> self-navigate) —
                      a remount there would abort the live stream and drop the
                      just-finished turn's artifact cards. Its restore effect instead
                      re-runs on an `id` change and reloads only when navigating to a
                      DIFFERENT saved session, so switching /chat/A→/chat/B still
                      shows the right one. */}
                  <Route path="/chat/:id" element={<ChatSession />} />
                  <Route path="/kb" element={<KbList />} />
                  <Route path="/kb/:id" element={<KbDetailRoute />} />
                  <Route path="/settings" element={<Settings />} />
                </Routes>
              </div>
            </main>
          </div>
        </ErrorBoundary>
        <ConnectionDialog />
        <Toaster />
      </div>
    </MotionConfig>
  )
}
