from __future__ import annotations

from resume_adaptation.hh_resume_fork_surface_probe import probe_resume_fork_surface


def test_probe_reports_create_surface_without_raw_resume_ids() -> None:
    resume_id = "abcdefgh12345678"
    html = f"""
    <html>
      <a href="/resume/{resume_id}">Delivery Manager</a>
      <a href="/applicant/resumes/new">Создать резюме</a>
      <script>
        window.__INITIAL_STATE__ = {{"resumeHash":"{resume_id}"}};
      </script>
    </html>
    """
    report = probe_resume_fork_surface(html)
    assert report["state"] == "PASS"
    assert report["inventory_resume_count"] == 1
    assert report["action_candidate_count"] == 1
    assert report["action_candidates"][0]["route_template"] == "/applicant/resumes/new"
    assert resume_id not in str(report)
    assert report["hh_mutation_count"] == 0
    assert report["application_submission_count"] == 0


def test_probe_ignores_footer_new_tracking_query_noise() -> None:
    resume_id = "abcdefgh12345678"
    html = f"""
    <html>
      <a href="/resume/{resume_id}">Delivery Manager</a>
      <a href="/applicant/resumes/new?hhtmFrom=resume_profile_front&hhtmFromLabel=create_resume_header">Создать резюме</a>
      <a href="/article/expert_resume?from=footer_new&hhtmFrom=resume_profile_front">Готовое резюме</a>
      <a href="/article/resume_audit?from=footer_new&hhtmFrom=resume_profile_front">Аудит резюме</a>
      <script>
        window.__INITIAL_STATE__ = {{"resumeHash":"{resume_id}"}};
      </script>
    </html>
    """
    report = probe_resume_fork_surface(html)
    assert report["state"] == "PASS"
    assert report["action_candidate_count"] == 1
    assert report["action_candidates"][0]["route_template"].startswith("/applicant/resumes/new")
