One-shot operator check, not an Argo Application. Verify the private controller
Service owns 10.43.141.219 and has one Ready endpoint on socrat-4. Create the
rendered policy and ConfigMap before the Job; use create, not apply/adoption.
Read the verdict and remove the Job and its Pods before removing the policy
and script. No DNS, Kubernetes credentials, public address or registry API
calls from the probe. A private off verdict does not prove public termination.
