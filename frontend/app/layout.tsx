import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Sherlog Holmes · Incident investigation",
  description: "From symptoms to source: evidence-backed root-cause investigation for microservices.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
