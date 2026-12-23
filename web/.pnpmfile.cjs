// openapi-typescript (the `gen:api` script, spec 0015 AC-4) prints with TypeScript's JS compiler API
// (`ts.factory`), which TypeScript 7, the native compiler this app builds with, no longer ships. So this
// hook gives openapi-typescript its own TypeScript 5 as a plain dependency instead of the app's as a peer.
// Nothing else resolves it. Drop this once openapi-typescript supports TypeScript 7.
module.exports = {
  hooks: {
    readPackage(pkg) {
      if (pkg.name === "openapi-typescript") {
        delete pkg.peerDependencies?.typescript;
        pkg.dependencies = { ...pkg.dependencies, typescript: "5.9.3" };
      }
      return pkg;
    },
  },
};
