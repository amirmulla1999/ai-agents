import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DataExport } from "../components/DataExport";
import { renderWithProviders } from "./utils";

describe("DataExport", () => {
  it("links to the download of your data", () => {
    renderWithProviders(<DataExport />);
    const link = screen.getByRole("link", { name: /Download my data/ });
    expect(link).toHaveAttribute("href", "/api/account/export");
    expect(link).toHaveAttribute("download");
  });
});
