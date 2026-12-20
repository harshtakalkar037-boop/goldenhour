export type Role = "admin" | "dispatcher" | "planner";
export type Level = "L1" | "L2" | "L3";
export type Band = "green" | "amber" | "red" | "unreachable";
export type Severity = "critical" | "serious" | "minor";
export type Designation = "yes" | "no" | "unknown";
export type Confidence = "verified" | "unverified" | "low";

export interface User {
  id: number;
  email: string;
  full_name: string;
  role: Role;
  is_active: boolean;
  created_at: string;
}

export interface HospitalInput {
  name: string;
  address: string | null;
  district: string | null;
  phone: string | null;
  lat: number;
  lon: number;
  emergency_24x7: boolean;
  has_ct: boolean;
  has_xray: boolean;
  general_surgery: boolean;
  neurosurgery: boolean;
  orthopaedics: boolean;
  scheme_designated: Designation;
  data_confidence: Confidence;
  source: string | null;
  notes: string | null;
  is_active: boolean;
}

export interface Hospital extends HospitalInput {
  id: number;
  level: Level | null;
  osm_id: string | null;
  last_verified_at: string | null;
  updated_at: string;
}

export interface Bucket {
  total_km: number;
  green_km: number;
  amber_km: number;
  red_km: number;
  unreachable_km: number;
  segments: number;
  coverage_pct: number;
  gap_pct: number;
}

export interface CoverageParams {
  speed_factor: number;
  golden_hour_min: number;
  green_max_min: number;
  coverage_level: Level;
  coverage_requires_designation: boolean;
}

export interface Summary {
  overall: Bucket;
  by_district: (Bucket & { name: string })[];
  by_road: (Bucket & { name: string })[];
  qualifying_hospitals: number;
  median_minutes: number | null;
  max_minutes: number | null;
  params: CoverageParams;
}

export interface Run {
  id: number;
  status: "pending" | "running" | "completed" | "failed";
  params: CoverageParams;
  summary: Summary | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface SegmentProps {
  id: number;
  road: string;
  road_name: string | null;
  district: string | null;
  length_km: number;
  minutes: number | null;
  band: Band;
  hospital: string | null;
}

export interface SegmentCollection {
  type: "FeatureCollection";
  features: { type: "Feature"; id: number; geometry: { type: "LineString"; coordinates: [number, number][] }; properties: SegmentProps }[];
}

export interface Gap {
  rank: number;
  road: string;
  road_name: string | null;
  districts: string[];
  segments: number[];
  length_km: number;
  worst_minutes: number | null;
  worst_point: [number, number];
  nearest_hospital: string | null;
  coords: [number, number][];
  unreachable: boolean;
}

export interface WhatIfResult {
  proposed: Summary;
  baseline_run_id: number | null;
  baseline_overall: Bucket;
  improved_segments: { segment_id: number; before: Band; after: Band; minutes: number | null; length_km: number; coordinates: [number, number][] }[];
  improved_km: number;
  unusable_sites: string[];
}

export interface HospitalBrief {
  id: number;
  name: string;
  level: Level | null;
  district: string | null;
  phone: string | null;
  address: string | null;
  lat: number;
  lon: number;
  scheme_designated: Designation;
  data_confidence: Confidence;
}

export interface DispatchCard {
  hospital: HospitalBrief;
  eta_min: number;
  score: number;
  penalties: Record<string, number>;
  meets_severity: boolean;
  within_golden_hour: boolean;
  /** Road-only route; estimated access connectors are exposed separately. */
  route?: [number, number][];
  route_geometry?: {
    road: [number, number][];
    access: ([number, number][])[];
    distance_km: number;
  } | null;
  distance_km?: number | null;
}

export interface DispatchResult {
  crash: { lat: number; lon: number; access_km: number | null };
  severity: Severity;
  required_level: Level;
  recommendations: DispatchCard[];
  nearest_any: DispatchCard;
  nearest_is_recommended: boolean;
  golden_hour_gap: boolean;
  stabilise_first: DispatchCard | null;
  time_cost_vs_nearest_min: number | null;
  params: { speed_factor: number; golden_hour_min: number; non_designated_penalty_min: number; low_confidence_penalty_min: number };
  router: string;
  log_id: number;
}

export interface DispatchLog {
  id: number;
  lat: number;
  lon: number;
  severity: Severity;
  recommended_hospital_id: number | null;
  eta_min: number | null;
  golden_hour_gap: boolean;
  result: DispatchResult;
  created_at: string;
  user_id: number | null;
}

export interface Config {
  speed_factor: number;
  non_designated_penalty_min: number;
  low_confidence_penalty_min: number;
  golden_hour_min: number;
  green_max_min: number;
  coverage_level: Level;
  coverage_requires_designation: boolean;
  updated_at: string;
}

export interface NetworkStatus {
  ready: boolean;
  message?: string;
  router: string;
  engine?: string;
  nodes?: number;
  edges?: number;
  segments: number;
  highway_km: number;
  source_file?: string;
  built_at?: string;
  is_demo: boolean;
}
