// Privacy notice → who to write to about your data, and where to complain if the answer is not enough.
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";

export function PrivacyContact() {
  const contact = useQuery({ queryKey: ["privacy-contact"], queryFn: () => api<{ email: string | null }>("/privacy/contact") });
  const email = contact.data?.email;
  return (
    <section>
      <h3 className="font-semibold text-slate-900">Questions and complaints</h3>
      <p className="mt-1">
        {email ? (
          <>
            Write to{" "}
            <a href={`mailto:${email}`} className="font-medium text-indigo-700 underline">
              {email}
            </a>{" "}
            to ask what is stored about you, to have it corrected or deleted, or to make a complaint.
          </>
        ) : (
          <>Write to the administrator of this site to ask what is stored about you, to have it corrected or deleted, or to make a complaint.</>
        )}{" "}
        If you are not satisfied with the answer, you can complain to the Data Protection Board of India or, in the EU, to your national data
        protection authority.
      </p>
    </section>
  );
}
