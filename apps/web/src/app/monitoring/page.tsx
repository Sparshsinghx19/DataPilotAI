import { redirect } from "next/navigation";

/** The Monitoring placeholder became the Operations Center in Milestone 7. */
export default function MonitoringPage() {
  redirect("/operations");
}
