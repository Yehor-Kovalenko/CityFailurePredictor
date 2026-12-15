import axios, { AxiosInstance } from "axios";
import {
  Incident,
  CreateIncidentRequest,
  UpdateIncidentStatusRequest,
  IncidentStatus,
  IncidentType, Notification,
  ForecastPoint,
} from "../types";
import { clearStoredSession, getStoredSession } from "./authStorage";

const API_BASE_URL = import.meta.env.VITE_API_URL || "http://localhost:9191";

function createApiClient(): AxiosInstance {
  const api = axios.create({
    baseURL: API_BASE_URL,
    withCredentials: true,
    headers: {
      "Content-Type": "application/json",
    },
  });

  api.interceptors.request.use((config) => {
    const session = getStoredSession();
    if (session?.accessToken) {
      config.headers.Authorization = `Bearer ${session.accessToken}`;
    }
    return config;
  });

  api.interceptors.response.use(
    (response) => response,
    (error) => {
      if (error?.response?.status === 401) {
        clearStoredSession();
      }
      return Promise.reject(error);
    },
  );

  return api;
}

class IncidentService {
  private api = createApiClient();

  async createIncident(request: CreateIncidentRequest): Promise<Incident> {
    const response = await this.api.post<Incident>("/incidents", request);
    return response.data;
  }

  async getIncidentPhoto(id: string): Promise<Blob> {
    const response = await this.api.get<Blob>(`/incidents/${id}/photo`, { responseType: "blob" });
    return response.data;
  }

  async getIncidentById(id: string): Promise<Incident> {
    const response = await this.api.get<Incident>(`/incidents/${id}`);
    return response.data;
  }

  async getAllIncidents(
    status?: IncidentStatus,
    type?: IncidentType,
  ): Promise<Incident[]> {
    const params: Record<string, string> = {};
    if (status) params.status = status;
    if (type) params.type = type;

    const response = await this.api.get<Incident[]>("/incidents/all", {
      params,
    });
    return response.data;
  }

  async updateIncidentStatus(
    id: string,
    request: UpdateIncidentStatusRequest,
  ): Promise<Incident> {
    const response = await this.api.patch<Incident>(
      `/incidents/${id}/status`,
      request,
    );
    return response.data;
  }

  async deleteIncident(id: string): Promise<void> {
    await this.api.delete(`/incidents/${id}`);
  }

  async getStatuses(): Promise<IncidentStatus[]> {
    const response = await this.api.get<IncidentStatus[]>(
      "/incidents/statuses",
    );
    return response.data;
  }
}

class NotificationService {
  private api = createApiClient();

  async getNotifications(): Promise<Notification[]> {
    const response = await this.api.get<Notification[]>("/notifications");
    return response.data;
  }

  async markNotificationAsRead(id: string): Promise<Notification> {
    const response = await this.api.patch<Notification>(`/notifications/${id}/read`);
    return response.data;
  }

  async getPushPublicKey(): Promise<string | null> {
    try {
      const response = await this.api.get<{ publicKey: string }>("/notifications/push/public-key");
      return response.data.publicKey;
    } catch (error) {
      if (axios.isAxiosError(error) && error.response?.status === 503) {
        return null;
      }
      throw error;
    }
  }

  async savePushSubscription(subscription: PushSubscriptionJSON): Promise<void> {
    await this.api.post("/notifications/push/subscriptions", subscription);
  }

  async deletePushSubscription(endpoint: string): Promise<void> {
    await this.api.delete("/notifications/push/subscriptions", { data: { endpoint } });
  }
}

// The id becomes part of the request path, so only plain identifiers are sent.
const HOUSEHOLD_ID = /^[A-Za-z0-9_.:-]{1,100}$/;

class ForecastService {
  private api = createApiClient();

  // Household forecasts are served to administrators only.
  async getHouseholds(query?: string): Promise<string[]> {
    const response = await this.api.get<string[]>("/decision/households/", {
      params: query ? { q: query } : {},
    });
    return response.data;
  }

  async getHouseholdForecast(householdId: string, limit?: number): Promise<ForecastPoint[]> {
    if (!HOUSEHOLD_ID.test(householdId)) {
      throw new Error("Invalid household id");
    }

    const response = await this.api.get<ForecastPoint[]>(
      `/decision/households/${encodeURIComponent(householdId)}/forecast`,
      { params: limit ? { limit } : {} },
    );
    return response.data;
  }
}

export const incidentService = new IncidentService();
export const notificationService = new NotificationService();
export const forecastService = new ForecastService();
