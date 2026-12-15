import React from "react";
import { ForecastPanel } from "./ForecastPanel";

interface AnalyticsViewProps {
  readonly canViewForecasts: boolean;
}

/** Household consumption forecasts are operator data: the gateway serves them to administrators only. */
export const AnalyticsView: React.FC<AnalyticsViewProps> = ({ canViewForecasts }) => {
  if (canViewForecasts) {
    return <ForecastPanel />;
  }

  return (
    <div className="bg-gradient-to-br from-dark-700 to-dark-800 border border-dark-600 rounded-xl p-4 sm:p-6">
      <h2 className="text-xl sm:text-2xl font-bold text-white">Analytics</h2>
      <p className="text-dark-400 mt-4">
        Consumption forecasts are available to administrators.
      </p>
    </div>
  );
};
