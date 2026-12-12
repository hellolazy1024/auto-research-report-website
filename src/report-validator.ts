import schema from "../schemas/DailyReport.schema.json";
import type { Report } from "./types";
import { createSchemaValidator } from "./json-schema-validator";

// Matches ajv-formats' Gregorian full-date check (without changing report data).
export function isFullDate(value: string): boolean {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return false;
  const [, year, month, day] = match.map(Number);
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return month >= 1 && month <= 12 && day >= 1 && day <= days[month - 1];
}
export const validReport = createSchemaValidator<Report>(schema, { formats: { date: isFullDate } });
