/** @type {import('next').NextConfig} */
export default process.env.NETLIFY ? {} : { output: "standalone" };
