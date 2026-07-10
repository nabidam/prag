// T1 scope: scaffold only — no router, no pages, no API calls yet
// (those land in T2, chunk A2 part 2). This proves the token layer
// (background/foreground/font) is wired end to end from globals.css
// through Tailwind utilities, per DESIGN.md's single-source rule.
export default function App() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background text-foreground">
      <div className="flex flex-col items-center gap-2">
        <span className="h-2 w-2 rounded-full bg-accent" aria-hidden="true" />
        <h1 className="text-title text-foreground">Proxy Pool Dashboard</h1>
        <p className="text-caption text-muted-foreground">scaffold — kernel journey pending</p>
      </div>
    </div>
  );
}
