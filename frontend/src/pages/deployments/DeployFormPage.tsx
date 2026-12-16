import { useParams, useNavigate, Link } from "@tanstack/react-router";
import { useForm, useStore } from "@tanstack/react-form";
import { z } from "zod/v4";
import {
  useListApplicationDriversQuery,
  useDeployMutation,
  type ServiceConfigInput,
} from "@/generated/graphql";
import { useQueryClient } from "@tanstack/react-query";
import { PageLayout } from "@/components/PageLayout";
import { LoadingState } from "@/components/LoadingState";
import { ErrorState } from "@/components/ErrorState";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { AlertCircle } from "lucide-react";
import { useState, useMemo, useEffect } from "react";
import { IfRole } from "@/auth/IfRole";
import { ParameterField } from "@/components/deployment/configuration/ParameterField";
import { ReplicasField } from "@/components/deployment/configuration/ReplicasField";
import { ServiceIngressFields } from "@/components/deployment/configuration/ServiceIngressFields";
import { servicesFormToInput } from "@/lib/deployment-input";
import { servicesWithInvalidSuffix } from "@/lib/fqdn-suffix";
import { servicesWithInvalidClass } from "@/lib/ingress-class";
import {
  compareVersionsLatestFirst,
  formatDriverVersionLabel,
  withDriverDirectory,
} from "@/lib/driverVersion";
import { replicaFieldError, replicaParameterFor } from "@/lib/replicas";
import { getsIngress } from "@/lib/service-ingress";
import { useDocumentTitle } from "@/hooks/use-document-title";
import {
  invalidApplicationVersionMessage,
  isApplicationVersionShape,
  normalizeApplicationVersion,
} from "@/lib/applicationVersion";

/**
 * Schema of the form. It is built per submit, because the version field's
 * message quotes the selected driver version's range.
 */
function buildDeployFormSchema(supportedVersions: string | null | undefined) {
  return z.object({
    name: z.string().min(1, "Deployment name is required"),
    applicationDriverVersionId: z
      .string()
      .min(1, "Application driver version is required"),
    // Empty (or only spaces) means "use the driver's default version": the
    // form sends null. Anything else, once trimmed, must be a PEP 440 version.
    // Range enforcement stays server-side; see lib/applicationVersion.ts.
    applicationVersion: z
      .string()
      .refine(
        (v) => !normalizeApplicationVersion(v) || isApplicationVersionShape(v),
        {
          message: invalidApplicationVersionMessage(supportedVersions),
        },
      ),
  });
}

export default function DeployFormPage() {
  useDocumentTitle("Deploy");
  const { environmentId } = useParams({
    from: "/environments/$environmentId/deploy",
  });
  const navigate = useNavigate();
  const {
    data: driversData,
    isLoading,
    error: driversError,
  } = useListApplicationDriversQuery();
  const deployMutation = useDeployMutation();
  const queryClient = useQueryClient();
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [taskResult, setTaskResult] = useState<{
    id: string;
    status: string;
    message?: string | null;
    deploymentId?: string | null;
  } | null>(null);

  const allVersions = useMemo(() => {
    if (!driversData) return [];
    // Newest first, so the first option of a driver is the version a deploy
    // without a choice would bind to.
    return driversData.applicationDrivers.flatMap((driver) =>
      [...driver.versions]
        .sort(compareVersionsLatestFirst)
        .map((v) => ({ ...v, driverName: driver.name })),
    );
  }, [driversData]);

  const form = useForm({
    defaultValues: {
      name: "",
      applicationDriverVersionId: "",
      applicationVersion: "",
    },
    validators: {
      onSubmit: ({ value }) => {
        const chosen = allVersions.find(
          (v) => v.id === value.applicationDriverVersionId,
        );
        const result = buildDeployFormSchema(
          chosen?.supportedVersions,
        ).safeParse(value);
        if (result.success) return undefined;
        const fieldErrors: Record<string, string> = {};
        for (const issue of result.error.issues) {
          const path = issue.path.join(".");
          if (path) fieldErrors[path] = issue.message;
        }
        return { fields: fieldErrors };
      },
    },
    onSubmit: async ({ value }) => {
      setSubmitError(null);
      const replicaComponents = Object.entries(componentReplicas).map(
        ([name, replicas]) => ({ name, replicas }),
      );
      // Deploy is disabled while a count is invalid; Enter in a field still submits.
      const firstInvalid = replicaComponents.find((c) =>
        replicaFieldError(c.replicas),
      );
      if (firstInvalid) {
        document.getElementById(`comp-${firstInvalid.name}-replicas`)?.focus();
        return;
      }
      // Same for an ingress class that is not a Kubernetes object name and an
      // FQDN suffix that is not a DNS name (#598).
      const firstInvalidClass = servicesWithInvalidClass(serviceIngress)[0];
      if (firstInvalidClass) {
        document
          .querySelector<HTMLInputElement>(
            `[aria-label="Ingress class for ${CSS.escape(firstInvalidClass)}"]`,
          )
          ?.focus();
        return;
      }
      const firstInvalidSuffix = servicesWithInvalidSuffix(serviceIngress)[0];
      if (firstInvalidSuffix) {
        document
          .querySelector<HTMLInputElement>(
            `[aria-label="FQDN suffix for ${CSS.escape(firstInvalidSuffix)}"]`,
          )
          ?.focus();
        return;
      }
      try {
        const overrides = serviceOverrides
          .map((o) => ({
            driverServiceName: o.driverServiceName.trim(),
            overrideName: o.overrideName.trim(),
          }))
          .filter((o) => o.driverServiceName && o.overrideName);
        const ingressRows = servicesFormToInput(serviceIngress) ?? [];
        const data = await deployMutation.mutateAsync({
          driver: selectedVersion!.driverName,
          // Pin the version the form shows, so its fields match the checks.
          driverVersionId: selectedVersion!.id,
          name: value.name,
          version:
            normalizeApplicationVersion(value.applicationVersion) || null,
          environmentId,
          parameters:
            Object.keys(dynamicParams).length > 0
              ? Object.entries(dynamicParams).map(([name, value]) => ({
                  name,
                  // The GraphQL `value` is the JSON scalar; parameter values
                  // are scalars (string/int/bool) so cast through the scalar
                  // input type the codegen expects.
                  value: value as Record<string, unknown>,
                }))
              : null,
          serviceNameOverrides: overrides.length > 0 ? overrides : null,
          // Only components with a count and services with an ingress override;
          // none of either means no config at all.
          config:
            replicaComponents.length > 0 || ingressRows.length > 0
              ? {
                  ...(replicaComponents.length > 0
                    ? { components: replicaComponents }
                    : {}),
                  ...(ingressRows.length > 0 ? { services: ingressRows } : {}),
                }
              : null,
        });
        queryClient.invalidateQueries({ queryKey: ["GetEnvironment"] });
        if (data.deploy) {
          setTaskResult(data.deploy);
        }
      } catch (err) {
        console.error("[deploy] mutation failed", err);
        setSubmitError(err instanceof Error ? err.message : "Unknown error");
      }
    },
  });

  const isSubmitting = useStore(form.store, (s) => s.isSubmitting);
  const selectedVersionId = useStore(
    form.store,
    (s) => s.values.applicationDriverVersionId,
  );

  const selectedVersion = allVersions.find((v) => v.id === selectedVersionId);
  // The options of the driver version select. Passed to its `items`, so that
  // its trigger shows the version's label instead of its id.
  const driverVersionOptions = allVersions.map((v) => ({
    value: v.id,
    label: `${v.driverName} v${withDriverDirectory(formatDriverVersionLabel(v), v)}`,
  }));

  const hasDefaultVersion = Boolean(selectedVersion?.defaultVersion);

  useEffect(() => {
    if (selectedVersion?.defaultVersion) {
      form.setFieldValue("applicationVersion", selectedVersion.defaultVersion);
    } else {
      form.setFieldValue("applicationVersion", "");
    }
  }, [selectedVersion, form]);

  const [dynamicParams, setDynamicParams] = useState<Record<string, unknown>>(
    {},
  );

  // Replica override per component of the selected driver version (023).
  const [componentReplicas, setComponentReplicas] = useState<
    Record<string, number>
  >({});

  const invalidReplicaComponents = Object.entries(componentReplicas)
    .filter(([, replicas]) => replicaFieldError(replicas))
    .map(([name]) => name);

  // Ingress class and FQDN suffix per external service of the selected
  // driver version (#598).
  const [serviceIngress, setServiceIngress] = useState<ServiceConfigInput[]>(
    [],
  );
  const invalidSuffixServices = servicesWithInvalidSuffix(serviceIngress);
  const invalidClassServices = servicesWithInvalidClass(serviceIngress);

  const [serviceOverrides, setServiceOverrides] = useState<
    Array<{ driverServiceName: string; overrideName: string }>
  >([]);

  const deployBlocked =
    invalidReplicaComponents.length > 0 ||
    invalidClassServices.length > 0 ||
    invalidSuffixServices.length > 0;

  if (isLoading) return <LoadingState message="Loading drivers..." />;

  if (driversError) {
    return <ErrorState message={driversError.message} />;
  }

  if (taskResult) {
    return (
      <PageLayout
        title="Deployment Submitted"
        breadcrumbs={[
          {
            label: "Environment",
            href: `/environments/${environmentId}`,
          },
          { label: "Deploy" },
        ]}
      >
        <Card className="max-w-lg mx-auto">
          <CardHeader>
            <CardTitle>Deployment Task Created</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="flex items-center gap-2">
              <span className="text-sm text-muted-foreground">Status:</span>
              <StatusBadge status={taskResult.status} />
            </div>
            {taskResult.message && (
              <p className="text-sm text-muted-foreground">
                {taskResult.message}
              </p>
            )}
            <div className="flex gap-2">
              <Button
                variant="outline"
                onClick={() =>
                  navigate({
                    to: "/environments/$environmentId",
                    params: { environmentId },
                  })
                }
              >
                Back to Environment
              </Button>
              {taskResult.deploymentId && (
                <Button asChild>
                  <Link
                    to="/environments/$environmentId/deployments/$deploymentId"
                    params={{
                      environmentId,
                      deploymentId: taskResult.deploymentId,
                    }}
                  >
                    View Deployment
                  </Link>
                </Button>
              )}
            </div>
          </CardContent>
        </Card>
      </PageLayout>
    );
  }

  return (
    <PageLayout
      title="Deploy Application"
      breadcrumbs={[
        {
          label: "Environment",
          href: `/environments/${environmentId}`,
        },
        { label: "Deploy" },
      ]}
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          e.stopPropagation();
          form.handleSubmit();
        }}
        className="max-w-lg mx-auto space-y-6"
      >
        {submitError && (
          <Alert variant="destructive">
            <AlertCircle className="h-4 w-4" />
            <AlertTitle>Deployment failed</AlertTitle>
            <AlertDescription>{submitError}</AlertDescription>
          </Alert>
        )}

        <form.Field name="name">
          {(field) => (
            <div className="space-y-2">
              <Label htmlFor="name">Deployment Name</Label>
              <Input
                id="name"
                placeholder="my-application"
                value={field.state.value}
                onChange={(e) => field.handleChange(e.target.value)}
                onBlur={field.handleBlur}
              />
              {field.state.meta.errors.length > 0 && (
                <p className="text-sm text-destructive">
                  {field.state.meta.errors[0]?.toString()}
                </p>
              )}
            </div>
          )}
        </form.Field>

        <form.Field name="applicationDriverVersionId">
          {(field) => (
            <div className="space-y-2">
              <Label htmlFor="driverVersion">Application Driver Version</Label>
              <Select
                items={driverVersionOptions}
                value={field.state.value}
                onValueChange={(value) => {
                  field.handleChange(value);
                  setDynamicParams({});
                  setComponentReplicas({});
                  setServiceIngress([]);
                }}
              >
                <SelectTrigger data-testid="driver-version-select">
                  <SelectValue placeholder="Select a driver version" />
                </SelectTrigger>
                <SelectContent>
                  {driverVersionOptions.map((option) => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {field.state.meta.errors.length > 0 && (
                <p className="text-sm text-destructive">
                  {field.state.meta.errors[0]?.toString()}
                </p>
              )}
            </div>
          )}
        </form.Field>

        <form.Field name="applicationVersion">
          {(field) => (
            <div className="space-y-2">
              <Label htmlFor="applicationVersion">
                Application Version
                {!hasDefaultVersion && (
                  <span className="text-destructive"> *</span>
                )}
              </Label>
              <Input
                id="applicationVersion"
                placeholder={
                  hasDefaultVersion
                    ? (selectedVersion?.defaultVersion ?? "1.0.0")
                    : "1.0.0"
                }
                value={field.state.value}
                onChange={(e) => field.handleChange(e.target.value)}
                onBlur={field.handleBlur}
              />
              {field.state.meta.errors.length > 0 && (
                <p className="text-sm text-destructive">
                  {field.state.meta.errors[0]?.toString()}
                </p>
              )}
              {selectedVersion?.supportedVersions && (
                <p className="text-xs text-muted-foreground">
                  Supported: {selectedVersion.supportedVersions}
                  {hasDefaultVersion &&
                    ` (default: ${selectedVersion.defaultVersion})`}
                </p>
              )}
            </div>
          )}
        </form.Field>

        {selectedVersion && selectedVersion.parameters.length > 0 && (
          <div className="space-y-4">
            <Label className="text-base">Parameters</Label>
            {selectedVersion.parameters.map((param) => (
              <ParameterField
                key={param.name}
                parameter={param}
                value={dynamicParams[param.name]}
                onChange={(value) =>
                  setDynamicParams((prev) => ({
                    ...prev,
                    [param.name]: value,
                  }))
                }
              />
            ))}
          </div>
        )}

        {selectedVersion && selectedVersion.componentConfigs.length > 0 && (
          <div
            role="group"
            aria-labelledby="component-replicas-heading"
            data-testid="component-replicas-section"
            className="space-y-3"
          >
            <Label id="component-replicas-heading" className="text-base">
              Component replicas
            </Label>
            <p className="text-xs text-muted-foreground">
              Optional. Set how many pods each component runs.
            </p>
            {selectedVersion.componentConfigs.map((component) => (
              <ReplicasField
                key={component.name}
                componentName={component.name}
                label={component.name}
                parameterLabel={
                  replicaParameterFor(
                    component.name,
                    selectedVersion.parameters,
                  )?.label ?? undefined
                }
                value={componentReplicas[component.name]}
                onChange={(next) =>
                  setComponentReplicas((prev) => {
                    const updated = { ...prev };
                    if (next === undefined) delete updated[component.name];
                    else updated[component.name] = next;
                    return updated;
                  })
                }
                driverDefault={component.replicas ?? null}
                singleton={component.singleton}
              />
            ))}
          </div>
        )}

        {/* Ingress class and FQDN suffix of each external service (#598). */}
        {selectedVersion?.services?.some(getsIngress) && (
          <div
            role="group"
            aria-labelledby="service-ingress-heading"
            data-testid="service-ingress-section"
            className="space-y-3"
          >
            <Label id="service-ingress-heading" className="text-base">
              Service ingress overrides
            </Label>
            <p className="text-xs text-muted-foreground">
              Optional. Set the ingress class or the FQDN suffix of one service.
              An empty field uses the value of the environment or cluster.
            </p>
            <ServiceIngressFields
              services={selectedVersion.services.map((service) => ({
                driverServiceName: service.name,
                scope: service.scope,
                kind: service.kind,
              }))}
              value={serviceIngress}
              onChange={setServiceIngress}
            />
          </div>
        )}

        {/* Service name overrides — optional per-driver-service renames. */}
        <div
          role="group"
          aria-labelledby="service-overrides-heading"
          className="space-y-3"
        >
          <Label id="service-overrides-heading" className="text-base">
            Service name overrides
          </Label>
          {serviceOverrides.length === 0 && (
            <p className="text-xs text-muted-foreground">
              Optional. Rename the services the driver publishes — for example,
              run two instances in the same environment under different service
              names.
            </p>
          )}
          {serviceOverrides.map((row, idx) => (
            <div
              key={idx}
              data-testid="service-override-row"
              className="flex gap-2 items-end"
            >
              <div className="flex-1 space-y-1">
                <Label htmlFor={`so-driver-service-${idx}`} className="text-xs">
                  Driver service
                </Label>
                <Input
                  id={`so-driver-service-${idx}`}
                  placeholder="simple-app"
                  value={row.driverServiceName}
                  onChange={(e) =>
                    setServiceOverrides((prev) =>
                      prev.map((r, i) =>
                        i === idx
                          ? { ...r, driverServiceName: e.target.value }
                          : r,
                      ),
                    )
                  }
                />
              </div>
              <div className="flex-1 space-y-1">
                <Label htmlFor={`so-override-${idx}`} className="text-xs">
                  Override name
                </Label>
                <Input
                  id={`so-override-${idx}`}
                  placeholder="intent"
                  value={row.overrideName}
                  onChange={(e) =>
                    setServiceOverrides((prev) =>
                      prev.map((r, i) =>
                        i === idx ? { ...r, overrideName: e.target.value } : r,
                      ),
                    )
                  }
                />
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() =>
                  setServiceOverrides((prev) =>
                    prev.filter((_, i) => i !== idx),
                  )
                }
              >
                Remove
              </Button>
            </div>
          ))}
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() =>
              setServiceOverrides((prev) => [
                ...prev,
                { driverServiceName: "", overrideName: "" },
              ])
            }
          >
            Add service name override
          </Button>
        </div>

        {deployBlocked && (
          <p
            id="deploy-blocked-reason"
            data-testid="deploy-blocked-reason"
            className="text-sm text-destructive"
          >
            {[
              invalidReplicaComponents.length > 0 &&
                `Fix the replica count of ${invalidReplicaComponents.join(", ")} before deploying.`,
              invalidClassServices.length > 0 &&
                `Fix the ingress class of ${invalidClassServices.join(", ")} before deploying.`,
              invalidSuffixServices.length > 0 &&
                `Fix the FQDN suffix of ${invalidSuffixServices.join(", ")} before deploying.`,
            ]
              .filter(Boolean)
              .join(" ")}
          </p>
        )}

        <div className="flex gap-2">
          <IfRole minimum="READ_WRITE">
            <Button
              type="submit"
              disabled={isSubmitting || deployBlocked}
              aria-describedby={
                deployBlocked ? "deploy-blocked-reason" : undefined
              }
            >
              {isSubmitting ? "Deploying..." : "Deploy"}
            </Button>
          </IfRole>
          <Button
            type="button"
            variant="outline"
            onClick={() =>
              navigate({
                to: "/environments/$environmentId",
                params: { environmentId },
              })
            }
          >
            Cancel
          </Button>
        </div>
      </form>
    </PageLayout>
  );
}
