import {afterEach, describe, expect, it, vi} from "vitest";
import {forecastService} from "@/services/api";

const api = (forecastService as unknown as { api: { get: (...args: unknown[]) => Promise<unknown> } }).api;

describe("forecastService.getHouseholdForecast", () => {
    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("requests the forecast of a plain household id", async () => {
        const get = vi.spyOn(api, "get").mockResolvedValue({data: []});

        await expect(forecastService.getHouseholdForecast("MAC000002", 48)).resolves.toEqual([]);

        expect(get).toHaveBeenCalledWith("/decision/households/MAC000002/forecast", {params: {limit: 48}});
    });

    it.each(["../decisions", "MAC/000002", "MAC 000002", "", "a".repeat(101), "MAC%2e%2e"])(
        "does not send a request for the id %j",
        async (householdId) => {
            const get = vi.spyOn(api, "get").mockResolvedValue({data: []});

            await expect(forecastService.getHouseholdForecast(householdId)).rejects.toThrow("Invalid household id");

            expect(get).not.toHaveBeenCalled();
        },
    );
});
