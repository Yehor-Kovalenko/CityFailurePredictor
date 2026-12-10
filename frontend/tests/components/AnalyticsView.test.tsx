import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AnalyticsView } from "../../src/components/AnalyticsView";

vi.mock("../../src/components/ForecastPanel", () => ({
  ForecastPanel: () => <div>forecast panel</div>,
}));

describe("AnalyticsView", () => {
  it("shows the forecast panel to an administrator", () => {
    render(<AnalyticsView canViewForecasts />);

    expect(screen.getByText("forecast panel")).toBeInTheDocument();
  });

  it("does not load forecasts for a regular user", () => {
    render(<AnalyticsView canViewForecasts={false} />);

    expect(screen.queryByText("forecast panel")).not.toBeInTheDocument();
    expect(screen.getByText("Consumption forecasts are available to administrators.")).toBeInTheDocument();
  });
});
