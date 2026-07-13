// pages/Login.tsx — S4 (Telegram login wizard). Renders without the shell
// (DESIGN.md §6: centered single-column card, no sidebar). Owns the step
// machine only; PhoneStep -> CodeStep -> PasswordStep (2FA accounts only)
// live in components/LoginSteps.tsx (TASKS.md T5: co-located, split out
// once past ~250 lines). The step machine advances on the API's returned
// `step` (ARCH §4/§5). On the terminal step's success, lib/api.ts
// invalidates the auth-status query — App.tsx's guard picks that up and
// redirects to S1 (no navigate() call needed here).
//
// T27, F5: also reads `useAuthStatus()` for its `phone` field (surfaced by
// the backend even while unauthenticated, once a login has completed this
// process's lifetime — `telegram/client.py::status()`) and passes it to
// PhoneStep as a prefill, so the Re-login path re-shows the same phone
// number instead of an empty field.
import { useState } from "react";

import { CodeStep, PasswordStep, PhoneStep, type WizardStep } from "@/components/LoginSteps";
import { useAuthStatus } from "@/lib/api";

export default function Login() {
  const [step, setStep] = useState<WizardStep>("phone");
  const { data: authStatus } = useAuthStatus();
  // UX.md S4's wireframe hardcodes "Step 1 of 3" — the true total (2 vs. 3)
  // is only known once verify-code resolves (2FA is account-dependent), so
  // "of 3" (the wizard's max length) is shown throughout rather than
  // guessed early and revised later.
  const stepNumber = step === "phone" ? 1 : step === "code" ? 2 : 3;

  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-5 text-foreground">
      <div className="flex w-full max-w-measure-form flex-col gap-5 rounded-lg border border-border bg-surface-raised p-6">
        <div className="flex flex-col gap-1">
          <h1 className="text-display text-foreground">Connect Telegram</h1>
          <p className="text-caption text-muted-foreground">Step {stepNumber} of 3</p>
        </div>
        {step === "phone" && <PhoneStep onAdvance={setStep} initialPhone={authStatus?.phone} />}
        {step === "code" && <CodeStep onAdvance={setStep} onBack={() => setStep("phone")} />}
        {step === "password" && <PasswordStep onBack={() => setStep("code")} />}
      </div>
    </div>
  );
}
