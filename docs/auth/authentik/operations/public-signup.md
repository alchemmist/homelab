# Public Wishlist signup

Link to `https://auth.socrat.alchemmist.xyz/signup`. This is a public enrollment endpoint, not an invitation. Do not bind it to the login page. The worker imports `files/wishlist-signup.yaml` from the Helm chart. The existing Wishlist authorization group must be named `app-wishlist-user`; enrollment does not create the group or change its application policy.

The flow collects an email address but does not verify ownership. Never use that address as proof of identity or automatically link existing app accounts by email. Enrollment creates a new External user; it does not log the user in. Sign in through Wishlist using the normal authentication and MFA flow.

After reconciliation, verify blueprint import status, both signup URL variants, and the absence of a signup link on the login page. With an approved disposable account, check duplicate username rejection, unchanged existing credentials, exact group membership, normal MFA, Wishlist access and denial at other protected apps. Check effective anti-abuse limits before advertising the link. Removing a mounted blueprint does not necessarily remove imported database objects: to suspend enrollment, deny the flow itself, not just the short URL.
