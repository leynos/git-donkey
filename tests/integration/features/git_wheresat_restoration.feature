Feature: Restore inherited content safely

  Background:
    Given a child branch stacked on a parent branch
    And the parent pull request was squash-merged into the trunk

  Scenario: A child restores its inherited content
    Given no stack record
    And the child restores a temporary edit to inherited content
    When I run git wheresat, naming the parent pull request, with deep scanning enabled
    Then the report names the pull request head as the exclusive replay boundary
    And the report proposes a backup ref and a rebase command with full object IDs
    And the command exits with status 0

  Scenario: A child repeats the landed addition
    Given no stack record
    And the child repeats the original landed addition
    When I run git wheresat, naming the parent pull request, with deep scanning enabled
    Then the report proposes no rebase command
    And the command exits with status 1
