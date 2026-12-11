from . import (admin, applications, assistant, auth, dashboard, extension, gmail, interview, jobs, organizations, outreach,
               privacy, resume_builder, resumes, settings, skill_gaps, tracking)

ROUTERS = [auth.router, admin.router, dashboard.router, jobs.router, resumes.router, applications.router,
           outreach.router, settings.router, assistant.router, extension.router, resume_builder.router, interview.router,
           skill_gaps.router, organizations.router, gmail.router, tracking.router, privacy.router]

__all__ = ["ROUTERS"]
