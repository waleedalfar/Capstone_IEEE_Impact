import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ConfirmButton } from "@/components/ui";

afterEach(cleanup);

it("runs the action only after the second click, and Cancel runs nothing", async () => {
  const act = vi.fn().mockResolvedValue(undefined);
  render(<ConfirmButton label="Withdraw" title="Withdraw this evidence?" body="It stops counting." confirmLabel="Withdraw it" onConfirm={act} />);
  fireEvent.click(screen.getByRole("button", { name: "Withdraw" }));
  expect(screen.getByText("Withdraw this evidence?")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(act).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Withdraw" }));
  fireEvent.click(screen.getByRole("button", { name: "Withdraw it" }));
  await waitFor(() => expect(act).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.queryByText("Withdraw this evidence?")).toBeNull());
});

it("keeps the dialog open and shows the error when the action fails", async () => {
  render(<ConfirmButton label="Drop" title="Drop this move?" body="b" confirmLabel="Drop it" onConfirm={() => Promise.reject(new Error("Already validated."))} />);
  fireEvent.click(screen.getByRole("button", { name: "Drop" }));
  fireEvent.click(screen.getByRole("button", { name: "Drop it" }));
  expect(await screen.findByText("Already validated.")).toBeTruthy();
  expect(screen.getByText("Drop this move?")).toBeTruthy();
});
