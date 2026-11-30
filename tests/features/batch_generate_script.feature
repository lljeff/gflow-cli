@e2e @e2e_image
Feature: Generate a character and pose combination from local PNGs
  Scenario: A completed combination is available for local resume
    Given a batch directory containing a character PNG, a pose PNG and a prompt
    When the batch script submits the combination through gflow
    Then the numbered output is a readable image and a second run plans no submissions
