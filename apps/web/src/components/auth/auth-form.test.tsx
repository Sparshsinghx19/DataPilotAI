import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AuthForm } from "@/components/auth/auth-form";
import { ApiError } from "@/lib/api/client";

const api = vi.hoisted(() => ({
  getAuthOptions: vi.fn(),
  register: vi.fn(),
  login: vi.fn(),
  resendVerification: vi.fn(),
}));
vi.mock("@/lib/api/auth", () => api);
const applySession = vi.fn();
vi.mock("@/components/auth/auth-provider", () => ({ useAuth: () => ({ applySession }) }));

const OPTIONS = {
  registration_enabled: true,
  email_verification_required: true,
  password_reset_available: true,
  turnstile_site_key: null,
};

describe("AuthForm", () => {
  it("asks a new user to confirm their email instead of signing in", async () => {
    api.getAuthOptions.mockResolvedValue(OPTIONS);
    api.register.mockResolvedValue({ verification_required: true, session: null, message: "x" });
    const user = userEvent.setup();
    render(<AuthForm mode="register" />);
    await user.type(screen.getByLabelText("Email"), "ann@example.com");
    await user.type(screen.getByLabelText("Password"), "a-long-passphrase-1");
    await user.type(screen.getByLabelText("Confirm password"), "a-long-passphrase-1");
    await user.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText("Check your inbox")).toBeTruthy();
    expect(applySession).not.toHaveBeenCalled();
    expect(api.register).toHaveBeenCalledWith("ann@example.com", "a-long-passphrase-1", undefined, null);
  });

  it("offers a new confirmation link when sign-in needs a confirmed email", async () => {
    api.getAuthOptions.mockResolvedValue(OPTIONS);
    api.login.mockRejectedValue(new ApiError("Confirm first", "email_not_verified", 403));
    api.resendVerification.mockResolvedValue({ status: "accepted", message: "On its way." });
    const user = userEvent.setup();
    render(<AuthForm mode="login" />);
    expect(await screen.findByRole("link", { name: "Forgot your password?" })).toBeTruthy();
    await user.type(screen.getByLabelText("Email"), "ann@example.com");
    await user.type(screen.getByLabelText("Password"), "whatever-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await user.click(await screen.findByRole("button", { name: "Resend confirmation link" }));
    await waitFor(() => expect(api.resendVerification).toHaveBeenCalledWith("ann@example.com", null));
    expect(await screen.findByText("On its way.")).toBeTruthy();
  });

  it("says when sign-up is closed", async () => {
    api.getAuthOptions.mockResolvedValue({ ...OPTIONS, registration_enabled: false });
    render(<AuthForm mode="register" />);
    expect(await screen.findByText(/Sign-up is not open/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Create account" })).toBeNull();
  });
});
