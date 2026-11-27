import { apiFetch } from "./http";

export type StaffCalendarRow = {
  id: number;
  organization_id: number;
  organization: string;
  last_name: string | null;
  first_name: string | null;
  middle_name: string | null;
  fio: string | null;
  position: string | null;
  category_code: string | null;
  contacts: string | null;
  legacy_vacations: string | null;
  legacy_deputies: string | null;
  birth_date: string | null;
  vacations: StaffVacation[];
};

export type StaffVacation = {
  id: number;
  employee_id: number;
  starts_on: string;
  ends_on: string;
  deputy_fio: string;
};

export type StaffVacationInput = {
  starts_on: string;
  ends_on: string;
  deputy_fio: string;
};

export type StaffCalendar = { can_edit: boolean; employees: StaffCalendarRow[] };

export type StaffCalendarUpdate = {
  birth_date?: string;
  clear_birth_date?: boolean;
};

export type Birthday = {
  employee_id: number;
  organization_id: number;
  last_name: string | null;
  first_name: string | null;
  middle_name: string | null;
  birth_date: string;
};

export const fetchStaffCalendar = () => apiFetch<StaffCalendar>("/data/staff-calendar");

export const updateStaffCalendar = (employeeId: number, body: StaffCalendarUpdate) =>
  apiFetch<StaffCalendarRow>(`/data/staff-calendar/${employeeId}`, { method: "PUT", body: JSON.stringify(body) });

export const createStaffVacation = (employeeId: number, body: StaffVacationInput) =>
  apiFetch<StaffVacation>(`/data/staff-calendar/${employeeId}/vacations`, { method: "POST", body: JSON.stringify(body) });

export const updateStaffVacation = (vacationId: number, body: StaffVacationInput) =>
  apiFetch<StaffVacation>(`/data/staff-calendar/vacations/${vacationId}`, { method: "PUT", body: JSON.stringify(body) });

export const deleteStaffVacation = (vacationId: number) =>
  apiFetch<{ ok: boolean }>(`/data/staff-calendar/vacations/${vacationId}`, { method: "DELETE" });

export const fetchBirthdays = (month: number) => apiFetch<Birthday[]>(`/data/birthdays?month=${month}`);
