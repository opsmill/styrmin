import type { ComponentReadiness } from "@/lib/component-readiness";

/** The dot before an endpoint or a component, colored by the component's readiness. */
export function ReadinessDot({
  readiness,
  testId,
}: {
  readiness: ComponentReadiness;
  testId: string;
}) {
  return (
    <div
      role="img"
      aria-label={readiness.label}
      title={readiness.label}
      data-testid={testId}
      data-readiness={readiness.state}
      className={`h-[7px] w-[7px] rounded-full ${readiness.dot}`}
    />
  );
}
