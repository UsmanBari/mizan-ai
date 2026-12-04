export default process.env.NETLIFY
  ? { output: "export", images: { unoptimized: true } }
  : { output: "standalone" };
