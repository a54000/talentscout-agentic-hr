import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Unmount after each test (automatic only when vitest globals are on).
afterEach(() => cleanup());
